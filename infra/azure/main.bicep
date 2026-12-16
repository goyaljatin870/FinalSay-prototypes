@description('Azure region for all FinalSay resources.')
param location string = resourceGroup().location

@description('Base name prefix for FinalSay resources (lowercase alphanumeric and hyphens).')
param appName string = 'finalsay'

@description('Container image reference in GHCR (e.g. ghcr.io/<owner>/finalsay-backend:latest).')
param containerImage string

@description('Exact HTTPS origin of the Azure Static Web App frontend for CORS and password-reset URLs.')
param frontendOrigin string

@secure()
@description('JWT signing secret (minimum 32 characters).')
param jwtSecret string

@secure()
@description('PostgreSQL administrator password.')
param postgresAdminPassword string

@secure()
@description('Shared secret for /api/ingest/cron.')
param cronSecret string = ''

@description('Minimum backend replicas (0 saves cost; set to 1 to eliminate cold starts and keep in-process hourly polling active).')
param minReplicas int = 0

@description('Optional SMTP server hostname for password-reset emails.')
param smtpHost string = ''

@description('Optional SMTP server port.')
param smtpPort string = '587'

@description('Optional SMTP username.')
param smtpUser string = ''

@secure()
@description('Optional SMTP password.')
param smtpPassword string = ''

@description('Optional SMTP sender email address.')
param smtpFrom string = ''

@description('Use STARTTLS for SMTP.')
param smtpUseTls string = 'true'

var uniqueSuffix = uniqueString(resourceGroup().id)
var storageName = toLower('${take(replace(appName, '-', ''), 10)}st${take(uniqueSuffix, 8)}')
var pgServerName = '${appName}-pg-${take(uniqueSuffix, 6)}'
var logAnalyticsName = '${appName}-logs-${take(uniqueSuffix, 6)}'
var caeName = '${appName}-env-${take(uniqueSuffix, 6)}'
var containerAppName = '${appName}-backend'
var swaName = '${appName}-web-${take(uniqueSuffix, 6)}'

resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2022-10-01' = {
  name: logAnalyticsName
  location: location
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
  }
}

resource containerAppEnv 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: caeName
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logAnalytics.properties.customerId
        sharedKey: logAnalytics.listKeys().primarySharedKey
      }
    }
  }
}

resource storageAccount 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageName
  location: location
  sku: {
    name: 'Standard_LRS'
  }
  kind: 'StorageV2'
  properties: {
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    allowBlobPublicAccess: false
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storageAccount
  name: 'default'
}

resource redactedContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: 'finalsay-redacted'
  properties: {
    publicAccess: 'None'
  }
}

resource pgServer 'Microsoft.DBforPostgreSQL/flexibleServers@2023-06-01-preview' = {
  name: pgServerName
  location: location
  sku: {
    name: 'Standard_B1ms'
    tier: 'Burstable'
  }
  properties: {
    version: '16'
    administratorLogin: 'finalsayadmin'
    administratorLoginPassword: postgresAdminPassword
    storage: {
      storageSizeGB: 32
    }
    backup: {
      backupRetentionDays: 7
      geoRedundantBackup: 'Disabled'
    }
    highAvailability: {
      mode: 'Disabled'
    }
  }
}

resource pgDatabase 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2023-06-01-preview' = {
  parent: pgServer
  name: 'finalsay'
}

resource pgFirewallAzure 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2023-06-01-preview' = {
  parent: pgServer
  name: 'AllowAzureServices'
  properties: {
    startIpAddress: '0.0.0.0'
    endIpAddress: '0.0.0.0'
  }
}

resource backendApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: containerAppName
  location: location
  properties: {
    managedEnvironmentId: containerAppEnv.id
    configuration: {
      ingress: {
        external: true
        targetPort: 8000
        transport: 'http'
        allowInsecure: false
      }
      secrets: [
        {
          name: 'jwt-secret'
          value: jwtSecret
        }
        {
          name: 'database-url'
          value: 'postgresql+psycopg2://finalsayadmin:${uriComponent(postgresAdminPassword)}@${pgServer.properties.fullyQualifiedDomainName}:5432/finalsay?sslmode=require'
        }
        {
          name: 'blob-conn'
          value: 'DefaultEndpointsProtocol=https;AccountName=${storageAccount.name};AccountKey=${storageAccount.listKeys().keys[0].value};EndpointSuffix=${environment().suffixes.storage}'
        }
        {
          name: 'cron-secret'
          value: cronSecret
        }
        {
          name: 'smtp-password'
          value: smtpPassword
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'finalsay-backend'
          image: containerImage
          resources: {
            cpu: json('1.0')
            memory: '2.0Gi'
          }
          env: [
            { name: 'FINALSAY_ENVIRONMENT', value: 'production' }
            { name: 'FINALSAY_COMPARISON_MODEL', value: 'semantic' }
            { name: 'FINALSAY_CORS_ORIGINS', value: frontendOrigin }
            { name: 'FINALSAY_PUBLIC_APP_URL', value: frontendOrigin }
            { name: 'FINALSAY_JWT_SECRET', secretRef: 'jwt-secret' }
            { name: 'FINALSAY_DATABASE_URL', secretRef: 'database-url' }
            { name: 'FINALSAY_AZURE_BLOB_CONNECTION_STRING', secretRef: 'blob-conn' }
            { name: 'FINALSAY_AZURE_BLOB_CONTAINER', value: 'finalsay-redacted' }
            { name: 'FINALSAY_CRON_SECRET', secretRef: 'cron-secret' }
            { name: 'FINALSAY_SCRAPE_INTERVAL_SECONDS', value: '3600' }
            { name: 'FINALSAY_SMTP_HOST', value: smtpHost }
            { name: 'FINALSAY_SMTP_PORT', value: smtpPort }
            { name: 'FINALSAY_SMTP_USER', value: smtpUser }
            { name: 'FINALSAY_SMTP_PASSWORD', secretRef: 'smtp-password' }
            { name: 'FINALSAY_SMTP_FROM', value: smtpFrom }
            { name: 'FINALSAY_SMTP_USE_TLS', value: smtpUseTls }
          ]
          probes: [
            {
              type: 'Liveness'
              httpGet: {
                path: '/api/health'
                port: 8000
              }
              initialDelaySeconds: 15
              periodSeconds: 30
            }
            {
              type: 'Readiness'
              httpGet: {
                path: '/api/health/ready'
                port: 8000
              }
              initialDelaySeconds: 20
              periodSeconds: 15
            }
          ]
        }
      ]
      scale: {
        minReplicas: minReplicas
        maxReplicas: 2
      }
    }
  }
}

resource staticWebApp 'Microsoft.Web/staticSites@2023-01-01' = {
  name: swaName
  location: location
  sku: {
    name: 'Free'
    tier: 'Free'
  }
  properties: {}
}

output backendUrl string = 'https://${backendApp.properties.configuration.ingress.fqdn}'
output staticWebAppHostname string = staticWebApp.properties.defaultHostname
output postgresHost string = pgServer.properties.fullyQualifiedDomainName
