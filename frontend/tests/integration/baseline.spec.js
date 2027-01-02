import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { login } from './helpers';

test.use({ reducedMotion: 'reduce' });
const allLanes = ['Branding', 'PR & Policy', 'Product', 'Social', 'Field Events', 'Triage'];

test('mobile console preserves usable goal, chat and navigation without horizontal overflow', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await login(page);
  const goal = page.getByLabel('Business Goal', { exact: true });
  await expect.poll(async () => (await goal.boundingBox()).width).toBeGreaterThan(250);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await expect(page.locator('canvas')).toHaveCount(0);
  await page.getByRole('button', { name: 'Open navigation', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Close navigation', exact: true })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('button', { name: 'Open navigation', exact: true })).toBeFocused();
  await page.getByRole('button', { name: 'Open navigation', exact: true }).click();
  await page.getByRole('button', { name: 'Agent Chat', exact: true }).click();
  await expect(page.getByRole('textbox', { name: 'Message to agent or triage command' })).toBeVisible();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.getByRole('textbox', { name: 'Message to agent or triage command' }).fill('/triage branding pr Compare product reliability');
  await expect(page.getByRole('button', { name: 'Send message' })).toBeInViewport();
  await page.screenshot({ path: testInfo.outputPath('console-mobile.png'), fullPage: true });
  for (const width of [360, 768]) {
    await page.setViewportSize({ width, height: 844 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await expect(page.getByRole('button', { name: 'Send message' })).toBeInViewport();
  }
});

test('reduced motion landing keeps results and footer readable without horizontal overflow', async ({ page }, testInfo) => {
  await page.goto('/');
  const results = page.locator('#results-stage');
  await results.scrollIntoViewIfNeeded();
  await expect(results.getByRole('tab', { name: 'Branding', exact: true })).toBeVisible();
  await expect(results.getByText('01 · Branding')).toBeVisible();
  await expect(page.locator('footer').getByRole('link', { name: 'Open console' })).toBeVisible();
  await expect(page.locator('footer').getByText('ASSAY')).toBeAttached();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(1366);
  await page.screenshot({ path: testInfo.outputPath('showcase-reduced-motion.png'), fullPage: true });
});

test('mobile landing opens manual agent picker, renders Product result, and avoids horizontal overflow', async ({ page }, testInfo) => {
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/#results');
  const results = page.locator('#results-stage');
  await results.scrollIntoViewIfNeeded();
  await results.getByRole('button', { name: 'Choose an agent' }).click();
  const picker = results.getByRole('group', { name: 'Choose an agent' });
  for (const label of allLanes) {
    await expect(picker.getByRole('button', { name: label, exact: true })).toBeVisible();
  }
  await picker.getByRole('button', { name: 'Product', exact: true }).click();
  await expect(results.getByText('03 · Product')).toBeVisible();
  await expect(results.getByRole('heading', { name: 'Two clear paths. Zero invented savings.' })).toBeVisible();
  await expect(page.locator('footer').getByRole('link', { name: 'Open console' })).toBeVisible();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({ path: testInfo.outputPath('showcase-mobile.png'), fullPage: true });
  for (const width of [360, 768]) {
    await page.setViewportSize({ width, height: 844 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  }
});

test('login and working console expose labelled, readable controls to assistive technology', async ({ page }, testInfo) => {
  await page.goto('/console');
  const loginResults = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze();
  await testInfo.attach('login-accessibility', { body: JSON.stringify(loginResults.violations, null, 2), contentType: 'application/json' });
  expect(loginResults.violations).toEqual([]);
  await login(page);
  const consoleResults = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze();
  await testInfo.attach('console-accessibility', { body: JSON.stringify(consoleResults.violations, null, 2), contentType: 'application/json' });
  expect(consoleResults.violations).toEqual([]);
  await page.getByRole('button', { name: 'Agent Chat', exact: true }).click();
  const chatResults = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze();
  await testInfo.attach('chat-accessibility', { body: JSON.stringify(chatResults.violations, null, 2), contentType: 'application/json' });
  expect(chatResults.violations).toEqual([]);
});
