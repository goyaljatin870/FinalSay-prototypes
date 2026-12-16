@description('Indian Azure region required so DU and Mumbai University firewalls allow outbound polling.')
param location string = 'centralindia'

@description('Base name prefix for the scheduled poller resources.')
param appName string = 'finalsay-in-poller'

@description('Container image reference in GHCR (e.g. ghcr.io/<owner>/finalsay-prototypes:latest).')
param containerImage string

@description('Public HTTPS /api base URL of the FinalSay backend.')
param apiUrl string

@description('Comma-separated institution slugs to poll from India.')
param slugs string = 'university-of-delhi,university-of-mumbai'

@secure()
@description('Shared FINALSAY_CRON_SECRET configured on the FinalSay backend.')
param cronSecret string

@description('Hourly cron schedule expression (UTC).')
param cronExpression string = '10 * * * *'

var uniqueSuffix = uniqueString(resourceGroup().id, location)
var logAnalyticsName = '${appName}-logs-${take(uniqueSuffix, 6)}'
var caeName = '${appName}-env-${take(uniqueSuffix, 6)}'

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

resource indiaPollerJob 'Microsoft.App/jobs@2024-03-01' = {
  name: appName
  location: location
  properties: {
    environmentId: containerAppEnv.id
    configuration: {
      replicaTimeout: 600
      replicaRetryLimit: 1
      triggerType: 'Schedule'
      scheduleTriggerConfig: {
        cronExpression: cronExpression
        parallelism: 1
        replicaCompletionCount: 1
      }
      secrets: [
        {
          name: 'cron-secret'
          value: cronSecret
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'poller'
          image: containerImage
          command: [
            'python'
            '-m'
            'finalsay.services.remote_sync'
            '--api-url'
            apiUrl
            '--slugs'
            slugs
            '--fail-on-error'
          ]
          resources: {
            cpu: json('0.5')
            memory: '1.0Gi'
          }
          env: [
            {
              name: 'FINALSAY_CRON_SECRET'
              secretRef: 'cron-secret'
            }
          ]
        }
      ]
    }
  }
}
