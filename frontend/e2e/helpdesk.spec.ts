import { expect, test } from '@playwright/test'

const unique = () => Math.random().toString(36).slice(2, 8)

test('a new workspace can triage a ticket from creation to first reply', async ({ page }) => {
  const id = unique()
  await page.goto('/register')
  await page.getByLabel('Company name').fill(`Acme ${id}`)
  await page.getByLabel('Your name').fill('Riley Owner')
  await page.getByLabel('Work email').fill(`owner-${id}@acme-e2e.com`)
  await page.getByLabel('Password').fill('correct horse battery')
  await page.getByRole('button', { name: 'Create workspace' }).click()
  await expect(page.getByRole('heading', { name: 'Good to see you, Riley' })).toBeVisible()

  await page.getByRole('link', { name: 'Tickets' }).click()
  await page.getByRole('button', { name: 'New ticket' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Subject').fill('Checkout fails on mobile')
  await dialog.getByLabel('Customer email').fill('customer@example.com')
  await dialog.getByLabel('Priority').selectOption('urgent')
  await dialog.getByRole('button', { name: 'Create ticket' }).click()

  await expect(page.getByRole('heading', { name: /#1 Checkout fails on mobile/ })).toBeVisible()
  await expect(page.getByText(/min left/)).toBeVisible()

  await page.getByLabel(/Reply to customer@example.com/).fill('Thanks, we are on it.')
  await page.getByRole('button', { name: 'Send reply' }).click()
  await expect(page.getByText('Thanks, we are on it.')).toBeVisible()
  await expect(page.getByText(/Answered in/)).toBeVisible()
  await expect(page.getByLabel('Status')).toHaveValue('pending')

  await page.getByRole('link', { name: 'Activity log' }).click()
  await expect(page.getByText(/commented ticket #1/)).toBeVisible()
})

test('workspaces are isolated from each other', async ({ browser }) => {
  const make = async (name: string) => {
    const page = await browser.newPage()
    const id = unique()
    await page.goto('/register')
    await page.getByLabel('Company name').fill(`${name} ${id}`)
    await page.getByLabel('Your name').fill(name)
    await page.getByLabel('Work email').fill(`${name.toLowerCase()}-${id}@isolation-e2e.com`)
    await page.getByLabel('Password').fill('correct horse battery')
    await page.getByRole('button', { name: 'Create workspace' }).click()
    await expect(page.getByText(`Good to see you, ${name}`)).toBeVisible()
    return page
  }
  const first = await make('First')
  await first.goto('/tickets')
  await first.getByRole('button', { name: 'New ticket' }).click()
  await first.getByLabel('Subject').fill('Private to First')
  await first.getByLabel('Customer email').fill('c@example.com')
  await first.getByRole('button', { name: 'Create ticket' }).click()
  await expect(first.getByRole('heading', { name: /Private to First/ })).toBeVisible()

  const second = await make('Second')
  await second.goto('/tickets')
  await expect(second.getByText('No tickets yet')).toBeVisible()
  await second.goto('/tickets/1')
  await expect(second.getByRole('alert')).toContainText('not found')
})
