import { expect, test } from '@playwright/test'

test.describe('FinalSay Student and Admin Portal E2E', () => {
  test('student registers, browses, submits notice, checks history & profile, and is blocked from admin', async ({
    page,
  }) => {
    const errors: string[] = []
    page.on('pageerror', (err) => errors.push(err.message))

    // 1. Register a fresh student
    const email = `e2e-student-${Date.now()}@example.com`
    await page.goto('/register')
    await page.getByLabel('Display name').fill('E2E Student')
    await page.getByLabel('Email').fill(email)
    await page.getByLabel(/Password/).fill('StudentPass123!')
    await page.getByLabel('College').selectOption({ index: 1 })
    await page.getByRole('button', { name: 'Create account' }).click()

    // 2. Lands on college notices feed
    await expect(page).toHaveURL(/\/notices/)
    await expect(page.getByRole('heading', { name: /Notices from/i })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'End Semester Examination Timetable' })).toBeVisible()

    // Search notices
    await page.getByLabel('Search notices').fill('Timetable')
    await page.getByRole('button', { name: 'Search' }).click()
    await expect(page.getByRole('heading', { name: 'End Semester Examination Timetable' })).toBeVisible()

    // 3. Submit a conflicting notice and view comparison result
    await page.getByRole('link', { name: 'Submit' }).click()
    await expect(page).toHaveURL(/\/submit/)
    await page
      .locator('textarea.submit-textarea')
      .fill(
        'Subject: End Semester Examination Timetable\nThe end semester examinations begin on 28 Nov 2026.',
      )
    await page.getByRole('button', { name: 'Compare this notice' }).click()
    await expect(page).toHaveURL(/\/result\/\d+/)
    await expect(page.getByRole('heading', { name: 'Notice check' })).toBeVisible()
    await expect(page.getByText('Suspicious', { exact: true })).toBeVisible()

    // 3b. Spoofed file upload rejection (magic-byte check -> HTTP 422 inline alert)
    await page.getByRole('link', { name: 'Submit' }).click()
    await expect(page).toHaveURL(/\/submit/)
    await page.locator('input.submit-file').setInputFiles({
      name: 'spoofed.png',
      mimeType: 'image/png',
      buffer: Buffer.from('NOT_A_REAL_PNG_FILE'),
    })
    await page.getByRole('button', { name: 'Compare this notice' }).click()
    await expect(page.locator('.error')).toBeVisible()

    // 3c. Topic follow alert flow
    await page.getByRole('link', { name: /Alerts/ }).click()
    await expect(page).toHaveURL(/\/alerts/)
    await page.getByLabel('Topic or department').fill('Examination')
    await page.getByRole('button', { name: 'Follow topic' }).click()
    await expect(page.getByText('Examination', { exact: true }).first()).toBeVisible()
    await page.getByRole('button', { name: 'Unfollow' }).first().click()

    // 4. Verify submission appears in student history
    await page.getByRole('link', { name: 'History' }).click()
    await expect(page).toHaveURL(/\/history/)
    await expect(page.getByRole('heading', { name: 'Verification history' })).toBeVisible()
    await expect(page.getByRole('link', { name: 'Open result' }).first()).toBeVisible()

    // 5. Role protection & escalation resistance: student cannot register as admin or call admin APIs
    for (const adminPath of ['/admin/dashboard', '/admin/users', '/admin/notices', '/admin/sources']) {
      await page.goto(adminPath)
      await expect(page.getByRole('heading', { name: 'Not authorized' })).toBeVisible()
    }
    const adminApiStatus = await page.evaluate(async () => {
      const token = localStorage.getItem('finalsay_token')
      const res = await fetch('/api/admin/stats', {
        headers: { Authorization: `Bearer ${token}` },
      })
      return res.status
    })
    expect(adminApiStatus).toBe(403)

    const privilegeEscalationRole = await page.evaluate(async () => {
      const regRes = await fetch('/api/auth/register', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          email: `escalate-${Date.now()}@example.com`,
          password: 'EscalatePass123!',
          role: 'admin',
        }),
      })
      const regData = await regRes.json()
      return regData.role ?? regData.user?.role
    })
    expect(privilegeEscalationRole).toBe('student')

    // 6. Profile edit + password change + re-login
    await page.getByRole('link', { name: 'Profile' }).click()
    await expect(page).toHaveURL(/\/profile/)
    await page.getByLabel('Display name').fill('Updated E2E Student')
    await page.getByRole('button', { name: 'Save profile' }).click()
    await expect(page.getByText('Profile saved.')).toBeVisible()

    await page.getByLabel('Current password').fill('StudentPass123!')
    await page.getByLabel(/^New password/).fill('StudentNewPass123!')
    await page.getByLabel('Confirm new password').fill('StudentNewPass123!')
    await page.getByRole('button', { name: 'Update password' }).click()
    await expect(page.getByText('Password changed successfully.')).toBeVisible()

    // Mobile responsive sanity check
    await page.setViewportSize({ width: 390, height: 844 })
    const overflowPx = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    )
    expect(overflowPx).toBeLessThanOrEqual(2)

    await page.getByRole('button', { name: 'Log out' }).click()
    await expect(page).toHaveURL(/\/login/)

    await page.getByLabel('Email').fill(email)
    await page.getByLabel('Password').fill('StudentNewPass123!')
    await page.getByRole('button', { name: 'Log in' }).click()
    await expect(page).toHaveURL(/\/notices/)
    expect(errors).toEqual([])
  })

  test('admin logs in, views dashboard stats, manages users, and reviews/creates notices', async ({
    page,
  }) => {
    const errors: string[] = []
    page.on('pageerror', (err) => errors.push(err.message))

    await page.goto('/login')
    await page.getByLabel('Email').fill('admin@finalsay.local')
    await page.getByLabel('Password').fill('AdminPass12345678!')
    await page.getByRole('button', { name: 'Log in' }).click()

    // 1. Admin Dashboard metrics
    await expect(page).toHaveURL(/\/admin\/dashboard/)
    await expect(page.getByRole('heading', { name: 'Admin dashboard' })).toBeVisible()
    await expect(page.getByText('Registered students')).toBeVisible()

    // 2. Users directory search & filter
    await page.getByRole('link', { name: 'Users' }).click()
    await expect(page).toHaveURL(/\/admin\/users/)
    await expect(page.getByRole('heading', { name: 'User management' })).toBeVisible()
    await expect(page.getByText('admin@finalsay.local').first()).toBeVisible()
    await page.getByPlaceholder('Email or display name').fill('admin@finalsay.local')
    await page.getByRole('button', { name: 'Search' }).click()
    await expect(page.getByText('admin@finalsay.local').first()).toBeVisible()

    // 3. Notice review CRUD, bulk flagging, CSV export & sort
    await page.getByRole('link', { name: 'Notice review' }).click()
    await expect(page).toHaveURL(/\/admin\/notices/)
    await page.getByText('Publish an official notice').click()
    const details = page.locator('details.admin-create-notice')
    await details.locator('select').selectOption({ index: 1 })
    await details.getByLabel('Notice title').fill('Playwright Official Circular')
    await details.getByLabel('Official content').fill('Issued by: Registrar\nPlaywright test circular body.')
    await details.getByRole('button', { name: 'Publish notice' }).click()
    await expect(page.getByText('Playwright Official Circular').first()).toBeVisible()

    // Bulk select first row & verify CSV export API returns valid text/csv
    const firstCheckbox = page.locator('tbody input[type="checkbox"]').first()
    await firstCheckbox.check()
    await page.getByRole('button', { name: 'Mark flagged' }).click()
    await expect(page.locator('.banner-ok')).toContainText(/flagged/i)
    await expect(page.locator('tbody tr').first()).toContainText(/flagged/i)

    const csvOk = await page.evaluate(async () => {
      const token = localStorage.getItem('finalsay_token')
      const res = await fetch('/api/admin/notices/export', {
        headers: { Authorization: `Bearer ${token}` },
      })
      const text = await res.text()
      return res.status === 200 && res.headers.get('content-type')?.includes('text/csv') && text.includes('Playwright Official Circular')
    })
    expect(csvOk).toBe(true)

    // Forgot-password route reachable after logout
    await page.getByRole('link', { name: 'Sources' }).click()
    await expect(page).toHaveURL(/\/admin\/sources/)
    await expect(page.getByRole('heading', { name: 'Institution sources' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Poll configured sources' })).toBeEnabled()

    await page.getByRole('link', { name: 'Integrity' }).click()
    await expect(page).toHaveURL(/\/admin\/provenance/)
    await expect(page.getByRole('heading', { name: 'Integrity anchoring' })).toBeVisible()

    await page.getByRole('button', { name: 'Log out' }).click()
    await expect(page).toHaveURL(/\/login/)
    await page.getByRole('link', { name: /Forgot password/i }).click()
    await expect(page).toHaveURL(/\/forgot-password/)
    await expect(page.getByRole('heading', { name: /Reset password/i })).toBeVisible()
    expect(errors).toEqual([])
  })
})
