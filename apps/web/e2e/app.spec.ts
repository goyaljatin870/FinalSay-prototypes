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

    // 4. Verify submission appears in student history
    await page.getByRole('link', { name: 'History' }).click()
    await expect(page).toHaveURL(/\/history/)
    await expect(page.getByRole('heading', { name: 'Verification history' })).toBeVisible()
    await expect(page.getByRole('link', { name: 'Open result' }).first()).toBeVisible()

    // 5. Role protection: student cannot open admin routes or call admin APIs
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

    // 2. Users directory
    await page.getByRole('link', { name: 'Users' }).click()
    await expect(page).toHaveURL(/\/admin\/users/)
    await expect(page.getByRole('heading', { name: 'User management' })).toBeVisible()
    await expect(page.getByText('admin@finalsay.local').first()).toBeVisible()

    // 3. Notice review CRUD + sort
    await page.getByRole('link', { name: 'Notice review' }).click()
    await expect(page).toHaveURL(/\/admin\/notices/)
    await page.getByText('Publish an official notice').click()
    const details = page.locator('details.admin-create-notice')
    await details.locator('select').selectOption({ index: 1 })
    await details.getByLabel('Notice title').fill('Playwright Official Circular')
    await details.getByLabel('Official content').fill('Issued by: Registrar\nPlaywright test circular body.')
    await details.getByRole('button', { name: 'Publish notice' }).click()
    await expect(page.getByText('Playwright Official Circular').first()).toBeVisible()

    // 4. Sources & Integrity pages
    await page.getByRole('link', { name: 'Sources' }).click()
    await expect(page).toHaveURL(/\/admin\/sources/)
    await expect(page.getByRole('heading', { name: 'Institution sources' })).toBeVisible()

    await page.getByRole('link', { name: 'Integrity' }).click()
    await expect(page).toHaveURL(/\/admin\/provenance/)
    await expect(page.getByRole('heading', { name: 'Integrity anchoring' })).toBeVisible()

    await page.getByRole('button', { name: 'Log out' }).click()
    await expect(page).toHaveURL(/\/login/)
    expect(errors).toEqual([])
  })
})
