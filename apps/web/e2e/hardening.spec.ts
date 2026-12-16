import { expect, test } from '@playwright/test'

test.describe('FinalSay Hardening Routes, Accessibility, and Mobile Layout', () => {
  test('landing overview, 404 route, keyboard focus, mobile layout, and forgot/reset password views render cleanly', async ({
    page,
  }) => {
    const errors: string[] = []
    page.on('pageerror', (err) => errors.push(err.message))

    await page.goto('/')
    await expect(
      page.getByRole('heading', { name: /Verify campus notices against official institutional records/i }),
    ).toBeVisible()
    await expect(page.getByRole('link', { name: 'Log in' }).first()).toBeVisible()

    // Keyboard skip-link & Tab focus check
    await page.keyboard.press('Tab')
    const skipLink = page.getByRole('link', { name: 'Skip to main content' })
    await expect(skipLink).toBeFocused()

    // Mobile viewport overflow check
    await page.setViewportSize({ width: 375, height: 812 })
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth + 1,
    )
    expect(overflow).toBe(false)

    await page.goto('/forgot-password')
    await expect(page.getByRole('heading', { name: 'Reset password' })).toBeVisible()
    await page.getByRole('link', { name: 'Apply reset token' }).click()
    await expect(page).toHaveURL(/\/reset-password/)
    await expect(page.getByRole('button', { name: 'Set new password' })).toBeVisible()

    await page.goto('/non-existent-route-check')
    await expect(page.getByRole('heading', { name: 'Page not found' })).toBeVisible()

    expect(errors).toEqual([])
  })
})
