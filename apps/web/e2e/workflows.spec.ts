import { expect, test } from '@playwright/test'

test.describe('Phase 5 Workflows: Reviewer, Issuer, Recovery, Altered Notice & 360px Mobile', () => {
  test('password recovery disabled state, validation, keyboard focus, and 360px mobile accessibility', async ({ page }) => {
    const errors: string[] = []
    page.on('pageerror', (err) => errors.push(err.message))

    await page.setViewportSize({ width: 360, height: 800 })
    await page.goto('/forgot-password')
    await expect(page.getByRole('heading', { name: 'Reset password' })).toBeVisible()
    await expect(page.getByText(/email delivery is not configured/i)).toBeVisible()
    await expect(page.getByRole('button', { name: 'Request reset' })).toBeDisabled()

    const overflowForgot = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    )
    expect(overflowForgot).toBeLessThanOrEqual(1)

    await page.goto('/reset-password')
    await page.getByLabel('Reset token').fill('sample-token-123')
    await page.getByLabel(/New password/).fill('ValidPass123!')
    await page.getByLabel('Confirm new password').fill('MismatchPass123!')
    await page.getByRole('button', { name: 'Set new password' }).click()
    await expect(page.getByText(/do not match/i)).toBeVisible()

    await page.goto('/login')
    await page.keyboard.press('Tab')
    const activeTag = await page.evaluate(() => document.activeElement?.tagName ?? '')
    expect(activeTag.length).toBeGreaterThan(0)

    expect(errors).toEqual([])
  })

  test('altered notice, dedicated reviewer resolution at /reviewer/case/:id, persisted queue, and student reload + print', async ({ page }) => {
    const errors: string[] = []
    page.on('pageerror', (err) => errors.push(err.message))

    // Student registers & submits an altered notice (changed date & fee -> Suspicious)
    const studentEmail = `e2e-p5-student-${Date.now()}@example.com`
    await page.goto('/register')
    await page.getByLabel('Display name').fill('Phase5 Student')
    await page.getByLabel('Email').fill(studentEmail)
    await page.getByLabel(/Password/).fill('StudentPass123!')
    await page.getByLabel('College').selectOption({ index: 1 })
    await page.getByRole('button', { name: 'Create account' }).click()
    await expect(page).toHaveURL(/\/notices/)

    await page.getByRole('link', { name: 'Submit' }).click()
    await expect(page).toHaveURL(/\/submit/)
    await page
      .locator('textarea.submit-textarea')
      .fill(
        'Subject: End Semester Examination Timetable\n' +
          'The end semester examinations begin on 29 December 2026. Pay Rs. 99999 late fee.',
      )
    await page.getByRole('button', { name: 'Compare this notice' }).click()
    await expect(page).toHaveURL(/\/result\/\d+/)
    await expect(page.getByText('Suspicious', { exact: true })).toBeVisible()

    // Submit an ambiguous notice that routes to the reviewer queue
    await page.getByRole('link', { name: 'Submit' }).click()
    await page
      .locator('textarea.submit-textarea')
      .fill('Annual cultural fest rehearsal schedule will be announced shortly by the coordinator.')
    await page.getByRole('button', { name: 'Compare this notice' }).click()
    await expect(page).toHaveURL(/\/result\/\d+/)
    const ambiguousResultUrl = new URL(page.url()).pathname

    await page.getByRole('button', { name: 'Log out' }).click()
    await expect(page).toHaveURL(/\/login/)

    // Dedicated reviewer logs in and resolves the open case via /reviewer/case/:id
    await page.getByLabel('Email').fill('reviewer@e2e.local')
    await page.getByLabel('Password').fill('ReviewerPass123!')
    await page.getByRole('button', { name: 'Log in' }).click()
    await expect(page).toHaveURL(/\/reviewer\/queue/)
    await expect(page.getByRole('heading', { name: /Review queue/i })).toBeVisible()

    const openLink = page.locator('a[href^="/reviewer/case/"]').first()
    await expect(openLink).toBeVisible()
    const href = await openLink.getAttribute('href')
    const caseId = href?.match(/\/reviewer\/case\/(\d+)/)?.[1]
    expect(caseId).toBeTruthy()
    await openLink.click()
    await expect(page).toHaveURL(new RegExp(`/reviewer/case/${caseId}$`))
    await expect(page.getByRole('heading', { name: new RegExp(`Review case #${caseId}`) })).toBeVisible()

    await page.getByLabel('Relationship label').selectOption('consistent')
    const resolveResPromise = page.waitForResponse(
      (res) => res.url().includes(`/api/reviewer/cases/${caseId}/resolve`) && res.request().method() === 'POST',
    )
    await page.getByRole('button', { name: 'Resolve case' }).click()
    const resolveRes = await resolveResPromise
    expect(resolveRes.status()).toBe(200)
    await expect(page.getByRole('heading', { name: new RegExp(`Case #${caseId} resolved`) })).toBeVisible()

    await page.getByRole('button', { name: 'Back to queue' }).click()
    await expect(page).toHaveURL(/\/reviewer\/queue/)
    await expect(page.locator(`a[href="/reviewer/case/${caseId}"]`)).toHaveCount(0)

    await page.getByRole('button', { name: 'Log out' }).click()
    await expect(page).toHaveURL(/\/login/)

    // Student reloads result page and observes the reviewer-resolved verdict + clean print layout
    await page.getByLabel('Email').fill(studentEmail)
    await page.getByLabel('Password').fill('StudentPass123!')
    await page.getByRole('button', { name: 'Log in' }).click()
    await expect(page).toHaveURL(/\/notices/)

    await page.goto(ambiguousResultUrl)
    await expect(page.getByText('Verified / Likely Genuine')).toBeVisible()
    await page.emulateMedia({ media: 'print' })
    await expect(page.locator('.navbar')).toBeHidden()
    await page.emulateMedia({ media: 'screen' })

    expect(errors).toEqual([])
  })

  test('dedicated issuer publishes official notice visible in student feed, with strict role isolation', async ({ page }) => {
    const errors: string[] = []
    page.on('pageerror', (err) => errors.push(err.message))

    const uniqueTitle = `Library Sunday Extension ${Date.now()}`
    await page.goto('/login')
    await page.getByLabel('Email').fill('issuer@e2e.local')
    await page.getByLabel('Password').fill('IssuerPass123!')
    await page.getByRole('button', { name: 'Log in' }).click()
    await expect(page).toHaveURL(/\/issuer\/publish/)
    await expect(page.getByRole('heading', { name: /Publish official notice/i })).toBeVisible()

    await page
      .getByLabel('Notice text')
      .fill(
        `Subject: ${uniqueTitle}\n` +
          'Issued by: Chief Librarian\n' +
          'Notice Date: 16 December 2026\n' +
          'Central reading room stays open until 11:00 PM on Sunday.',
      )
    await page.getByLabel('Institution').selectOption({ label: 'E2E State University' })
    const publishResPromise = page.waitForResponse(
      (res) => res.url().includes('/api/issuer/publish') && res.request().method() === 'POST',
    )
    await page.getByRole('button', { name: 'Publish' }).click()
    const publishRes = await publishResPromise
    expect(publishRes.status()).toBe(201)
    await expect(page.getByRole('heading', { name: /Published notice #\d+/i })).toBeVisible()

    await page.goto('/admin/users')
    await expect(page.getByText(/Not authorized/i)).toBeVisible()

    await page.getByRole('button', { name: 'Log out' }).click()
    await expect(page).toHaveURL(/\/login/)

    // Sample student sees newly published official notice in the /notices feed
    await page.getByLabel('Email').fill('student@finalsay.local')
    await page.getByLabel('Password').fill('Student123!')
    await page.getByRole('button', { name: 'Log in' }).click()
    await expect(page).toHaveURL(/\/notices/)
    await page.getByLabel('Search notices').fill(uniqueTitle)
    await page.getByRole('button', { name: 'Search', exact: true }).click()
    await expect(page.getByText(uniqueTitle).first()).toBeVisible()

    // Role isolation: student cannot open reviewer queue or issuer publish
    await page.goto('/reviewer/queue')
    await expect(page.getByText(/Not authorized/i)).toBeVisible()
    await page.goto('/issuer/publish')
    await expect(page.getByText(/Not authorized/i)).toBeVisible()

    expect(errors).toEqual([])
  })
})
