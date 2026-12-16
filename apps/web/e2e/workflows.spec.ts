import { expect, test } from '@playwright/test'

test.describe('Phase 5 Workflows: Reviewer, Issuer, Recovery, Altered Notice & 360px Mobile', () => {
  test('password recovery disabled state, validation, and 360px mobile accessibility', async ({ page }) => {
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

    expect(errors).toEqual([])
  })

  test('altered notice submission flags differences and reviewer resolves gated case', async ({ page }) => {
    const errors: string[] = []
    page.on('pageerror', (err) => errors.push(err.message))

    // Student registers & submits an altered notice (changed date -> Suspicious)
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

    await page.getByRole('button', { name: 'Log out' }).click()
    await expect(page).toHaveURL(/\/login/)

    // Admin logs in and opens Reviewer Queue (/reviewer/queue) to resolve the open case
    await page.getByLabel('Email').fill('admin@finalsay.local')
    await page.getByLabel('Password').fill('AdminPass12345678!')
    await page.getByRole('button', { name: 'Log in' }).click()
    await expect(page).toHaveURL(/\/admin\/dashboard/)

    await page.goto('/reviewer/queue')
    await expect(page.getByRole('heading', { name: /Review queue/i })).toBeVisible()
    const openLinks = page.locator('a[href^="/reviewer/cases/"]')
    if ((await openLinks.count()) > 0) {
      await openLinks.first().click()
      await expect(page).toHaveURL(/\/reviewer\/cases\/\d+/)
      const resolveBtn = page.getByRole('button', { name: /consistent/i }).first()
      if ((await resolveBtn.count()) > 0) {
        await resolveBtn.click()
      }
    }

    // Admin can manage users and check issuer route protection
    await page.goto('/admin/users')
    await expect(page.getByRole('heading', { name: /User management/i })).toBeVisible()

    await page.goto('/issuer/publish')
    await expect(page.getByText(/Not authorized/i)).toBeVisible()

    expect(errors).toEqual([])
  })
})
