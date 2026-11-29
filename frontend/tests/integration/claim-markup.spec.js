import { createHash } from 'node:crypto';
import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';

const stageFor = page => page.getByRole('region', { name: 'PR & Policy: How it works' });
const resultOpener = page => page.locator('#results').getByRole('button', { name: 'How it works for PR & Policy' });
const recordPath = '/examples/pr.json';

for (const entry of ['comparison', 'dossier']) {
  test(`PR claim markup uses the saved example and returns to its ${entry} opener`, async ({ page }) => {
    const api = [];
    page.on('request', req => {
      if (new URL(req.url()).pathname.startsWith('/api/')) api.push(req.url());
    });
    const saved = await (await page.request.get(recordPath)).json();
    if (entry === 'dossier') {
      await page.setViewportSize({ width: 390, height: 844 });
      await page.emulateMedia({ reducedMotion: 'reduce' });
      await page.goto('/?agent=pr&tile=pr-2#agents');
    } else {
      await page.goto('/#results');
    }
    const opener = entry === 'dossier'
      ? page.getByRole('dialog', { name: 'PR & Policy' }).getByRole('button', { name: 'How it works' })
      : resultOpener(page);
    await opener.focus();
    await opener.press('Enter');
    const stage = stageFor(page);
    await expect(stage.getByRole('heading', { name: 'Proposed claim' })).toBeVisible();
    await expect(stage.locator('blockquote mark')).toHaveText('zero-waste');
    await expect(stage.getByRole('heading', { name: 'Evidence checkpoint' })).toBeVisible();
    await expect(stage.getByRole('link', { name: saved.sources[0].title })).toHaveAttribute('href', saved.sources[0].url);
    await expect(stage.getByRole('heading', { name: 'Recommendation' })).toBeVisible();
    await expect(stage).toContainText(saved.result);
    await expect(stage.getByText('Human review required', { exact: true })).toBeVisible();
    await expect(stage).toContainText(/no.{0,32}decision.{0,32}recorded|no.{0,32}recorded.{0,32}decision/i);
    const accessible = await new AxeBuilder({ page }).include('.connected-explanation')
      .withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze();
    expect(accessible.violations).toEqual([]);
    if (entry === 'dossier') {
      expect(await stage.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
      await page.keyboard.press('Escape');
      await expect(page).toHaveURL(/tile=pr-2/);
    } else {
      await page.emulateMedia({ reducedMotion: 'reduce' });
      await page.goBack();
      await expect(page.locator('#results').getByRole('combobox', { name: 'Second specialist' })).toHaveAttribute('data-value', 'pr');
    }
    await expect(opener).toBeFocused();
    await expect(opener).toBeInViewport();
    await expect(stage).toHaveCount(0);
    expect(api).toEqual([]);
  });
}

test('a failed PR example keeps role guidance and recovers from inside the explanation', async ({ page }) => {
  let failing = true;
  await page.route('**/examples/pr.json', route => failing ? route.fulfill({ status: 503 }) : route.continue());
  await page.goto('/#results');
  await resultOpener(page).click();
  const stage = stageFor(page);
  await expect(stage.getByRole('alert')).toBeVisible();
  await expect(stage.getByText('Isolate the claim and its supporting evidence.')).toBeVisible();
  await expect(stage.getByRole('heading', { name: 'Recommendation' })).toHaveCount(0);
  failing = false;
  await stage.getByRole('button', { name: 'Try again' }).click();
  await expect(stage.getByRole('heading', { name: 'Evidence checkpoint' })).toBeVisible();
  await expect(stage.getByRole('alert')).toHaveCount(0);
});

test('closing or switching a pending PR explanation never replaces the visitor’s latest stage', async ({ page }) => {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route('**/examples/pr.json', async route => { await pending; await route.continue(); });
  try {
    await page.goto('/#results', { waitUntil: 'domcontentloaded' });
    const opener = resultOpener(page), stage = stageFor(page);
    await opener.click();
    await expect(stage.getByRole('status')).toContainText(/Loading example/);
    await stage.getByRole('button', { name: 'Close explanation' }).click();
    await expect(opener).toBeFocused();
    await opener.click();
    await expect(stage.getByRole('status')).toBeVisible();
    await page.locator('#results').getByRole('button', { name: 'How it works for Branding' }).click();
    const branding = page.getByRole('region', { name: 'Branding: How it works' });
    await expect(branding).toBeVisible();
    const response = page.waitForResponse('**/examples/pr.json');
    release();
    await (await response).finished();
    await expect(page.locator('#results').getByText('Flagged for human review', { exact: true })).toBeVisible();
    await expect(branding).toBeVisible();
    await expect(stage).toHaveCount(0);
    await opener.click();
    await expect(stage.getByRole('heading', { name: 'Evidence checkpoint' })).toBeVisible();
  } finally { release(); }
});

test('the inspector opens in motion, pauses, seeks by keyboard, and holds its read-only result', async ({ page }) => {
  const requests = [];
  page.on('request', request => {
    if (new URL(request.url()).pathname.startsWith('/api/') || request.method() !== 'GET') {
      requests.push([request.method(), request.url()]);
    }
  });
  await page.clock.install();
  await page.goto('/#results');
  await resultOpener(page).press('Enter');
  const stage = stageFor(page);
  const instrument = stage.locator('.claim-markup');
  const button = name => stage.getByRole('button', { name, exact: true });
  const currentBeat = stage.locator('button[aria-current="step"]');

  await expect(button('Pause')).toBeVisible();
  await button('Pause').press('Space');
  await expect(instrument).toHaveAttribute('data-playback', 'paused');
  const pausedBeat = await currentBeat.innerText();
  await page.clock.fastForward(8000);
  await expect(currentBeat).toHaveText(pausedBeat);
  await expect(button('Play')).toBeVisible();
  await stage.getByRole('button', { name: /02.*Evidence checkpoint/i }).press('Enter');
  await expect(currentBeat).toHaveAccessibleName(/Evidence checkpoint/i);
  await expect(instrument).toHaveAttribute('data-playback', 'paused');
  await page.clock.fastForward(8000);
  await expect(currentBeat).toHaveAccessibleName(/Evidence checkpoint/i);
  await button('Play').press('Space');
  await expect(button('Pause')).toBeVisible();
  await page.clock.fastForward(6500);
  await expect(instrument).toHaveAttribute('data-playback', 'complete');
  await expect(currentBeat).toHaveAccessibleName(/Human review gate/i);
  await expect(stage.getByRole('heading', { name: 'Human review required' })).toBeVisible();
  await page.clock.fastForward(7500);
  await expect(instrument).toHaveAttribute('data-playback', 'complete');
  await button('Replay').press('Enter');
  await expect(currentBeat).toHaveAccessibleName(/Proposed claim/i);
  await expect(button('Pause')).toBeVisible();
  await stage.getByRole('button', { name: /03.*Human review gate/i }).press('Enter');
  await stage.getByRole('button', { name: /01.*Proposed claim/i }).press('Enter');
  await expect(currentBeat).toHaveAccessibleName(/Proposed claim/i);
  await expect(instrument).toHaveAttribute('data-playback', 'paused');
  expect(requests).toEqual([]);
});

test('changing role, closing, or going Back during playback cancels the active instrument', async ({ page }) => {
  await page.goto('/#results');
  const opener = resultOpener(page), stage = stageFor(page);
  const branding = page.getByRole('region', { name: 'Branding: How it works' });
  await opener.press('Enter');
  await expect(stage.getByRole('button', { name: 'Pause', exact: true })).toBeVisible();
  await page.locator('#results').getByRole('button', { name: 'How it works for Branding' }).press('Enter');
  await expect(branding).toBeVisible();
  await expect(page.locator('.claim-markup')).toHaveCount(0);
  await opener.press('Enter');
  await expect(stage.locator('button[aria-current="step"]')).toHaveAccessibleName(/Proposed claim/i);
  await stage.getByRole('button', { name: 'Close explanation' }).press('Enter');
  await expect(opener).toBeFocused();
  await opener.press('Enter');
  await expect(stage.getByRole('button', { name: 'Pause', exact: true })).toBeVisible();
  await page.goBack();
  await expect(stage).toHaveCount(0);
  await expect(opener).toBeFocused();
  await opener.press('Enter');
  await expect(page.locator('.claim-markup')).toHaveCount(1);
  await expect(stage.locator('button[aria-current="step"]')).toHaveAccessibleName(/Proposed claim/i);
});

test('runtime reduced motion cancels playback and preserves the narrow dossier poster without WebGL', async ({ page }) => {
  await page.addInitScript(() => {
    const getContext = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (kind, ...options) {
      return /webgl/i.test(kind) ? null : getContext.call(this, kind, ...options);
    };
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/?agent=pr&tile=pr-2#agents');
  const opener = page.getByRole('dialog', { name: 'PR & Policy' }).getByRole('button', { name: 'How it works' });
  await opener.press('Enter');
  const stage = stageFor(page);
  const pause = stage.getByRole('button', { name: 'Pause', exact: true });
  await expect(pause).toBeVisible();
  await expect(stage.getByRole('heading', { name: 'Human review required' })).toBeInViewport();
  await pause.focus();
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await expect(stage.locator('.claim-markup')).toHaveAttribute('data-playback', 'poster');
  await expect(stage.getByRole('button', { name: /^(Play|Pause|Replay)$/ })).toHaveCount(0);
  await expect(stage.getByRole('heading', { level: 3 })).toBeFocused();
  await expect(stage.getByRole('heading', { name: 'Human review required' })).toBeVisible();
  await expect(stage.getByRole('link', { name: /FTC/ })).toBeVisible();
  expect(await stage.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await expect(stage.getByRole('button', { name: 'Replay', exact: true })).toBeVisible();
  await expect(stage.getByRole('button', { name: 'Pause', exact: true })).toHaveCount(0);
  await stage.getByRole('button', { name: 'Replay', exact: true }).press('Enter');
  await expect(stage.getByRole('button', { name: 'Pause', exact: true })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(opener).toBeFocused();
  await expect(stage).toHaveCount(0);
});

test('a checksum-valid record with missing evidence cannot start the inspector', async ({ page }) => {
  const saved = await (await page.request.get(recordPath)).json();
  const body = JSON.stringify({ ...saved, sources: [] });
  const checksum = createHash('sha256').update(body).digest('hex');
  await page.route('**/examples/manifest.json', async route => {
    const response = await route.fetch();
    const manifest = await response.json();
    manifest.examples.find(example => example.agent === 'pr').sha256 = checksum;
    await route.fulfill({ json: manifest });
  });
  await page.route('**/examples/pr.json', route => route.fulfill({ contentType: 'application/json', body }));
  await page.goto('/#results');
  await resultOpener(page).press('Enter');
  const stage = stageFor(page);
  await expect(stage.getByRole('alert')).toBeVisible();
  await expect(stage.getByRole('button', { name: 'Try again' })).toBeVisible();
  await expect(stage.getByRole('button', { name: /^(Play|Pause|Replay)$/ })).toHaveCount(0);
  await expect(stage.getByRole('link', { name: /FTC/ })).toHaveCount(0);
});
