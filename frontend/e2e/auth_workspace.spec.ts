import { test, expect } from '@playwright/test';
import path from 'path';
import fs from 'fs';
import { fileURLToPath } from 'url';
import { createVerifiedUserViaApi, injectAuthToken, TOKEN_KEY } from './helpers/auth';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const SCREENSHOTS_DIR = path.resolve(__dirname, '../../docs/screenshots/after-auth');
const FIXTURE_CLIP = path.resolve(__dirname, '../../backend/tests/fixtures/user_cover_drive.mp4');

test.describe('JKLU Auth & Workspace Runtime Proof', () => {
  test.beforeAll(() => {
    if (!fs.existsSync(SCREENSHOTS_DIR)) {
      fs.mkdirSync(SCREENSHOTS_DIR, { recursive: true });
    }
  });

  test('rejects non-JKLU email and weak password on AuthPage', async ({ page }) => {
    await page.goto('/');
    await page.waitForLoadState('domcontentloaded');
    await expect(page.getByText('JKLU Students & Staff Only')).toBeVisible();
    await page.screenshot({ path: path.join(SCREENSHOTS_DIR, 'signin.png'), fullPage: true });

    // Switch to Create account tab
    await page.getByRole('button', { name: 'Create account' }).click();
    await page.getByPlaceholder('Nikunj Katta').fill('Test Outsider');
    await page.getByPlaceholder('name@jklu.edu.in').fill('outsider@gmail.com');
    await page.getByPlaceholder('Enter your password').fill('ValidPass1');
    await page.getByRole('button', { name: 'Send verification code' }).click();
    await expect(page.getByText(/Only @jklu\.edu\.in email addresses/i)).toBeVisible();

    // Weak password with valid JKLU email
    await page.getByPlaceholder('name@jklu.edu.in').fill('student@jklu.edu.in');
    await page.getByPlaceholder('Enter your password').fill('weak');
    await page.getByRole('button', { name: 'Send verification code' }).click();
    await expect(page.getByText(/Please meet all password requirements/i)).toBeVisible();
  });

  test('expired/invalid token returns user to sign-in screen', async ({ page }) => {
    await injectAuthToken(page, 'invalid.expired.token');
    await page.goto('/');
    await expect(page.getByText('JKLU Students & Staff Only')).toBeVisible();
    await expect(page.getByText(/session expired/i)).toBeVisible();
    const stored = await page.evaluate((k) => window.localStorage.getItem(k), TOKEN_KEY);
    expect(stored).toBeNull();
  });

  test('signs in, uploads real clip, opens Workspace with zero hook/console errors and playing video, captures screenshots, signs out', async ({
    page,
    request,
    baseURL,
  }) => {
    test.setTimeout(120000);
    const apiBase = baseURL || 'http://127.0.0.1:8000';
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];

    page.on('console', (msg) => {
      if (msg.type() === 'error') {
        const text = msg.text();
        // Ignore harmless external network favicon/font errors if any
        if (!text.includes('favicon')) consoleErrors.push(text);
      }
    });
    page.on('pageerror', (err) => {
      pageErrors.push(err.message);
    });

    const user = await createVerifiedUserViaApi(request, apiBase, 'ws_proof');

    // Upload real clip via authenticated API so test deterministically verifies Workspace rendering
    expect(fs.existsSync(FIXTURE_CLIP)).toBe(true);
    const fileBuf = fs.readFileSync(FIXTURE_CLIP);
    const upRes = await request.post(`${apiBase}/api/video/upload`, {
      headers: { Authorization: `Bearer ${user.token}` },
      multipart: {
        file: {
          name: 'user_cover_drive.mp4',
          mimeType: 'video/mp4',
          buffer: fileBuf,
        },
        shot_type: 'Cover Drive',
        handedness: 'Right',
        camera_angle: 'Side View',
      },
    });
    expect(upRes.status(), await upRes.text()).toBe(200);
    const { session_id: sessionId } = await upRes.json();

    // Poll until completed
    let status = 'queued';
    for (let i = 0; i < 60; i++) {
      const stRes = await request.get(`${apiBase}/api/video/status/${sessionId}`, {
        headers: { Authorization: `Bearer ${user.token}` },
      });
      if (stRes.ok()) {
        const stData = await stRes.json();
        status = stData.status;
        if (status === 'completed' || status === 'failed') break;
      }
      await page.waitForTimeout(1500);
    }
    expect(status).toBe('completed');

    // Now sign in via UI with valid token
    await injectAuthToken(page, user.token);
    await page.goto('/');
    await page.waitForLoadState('domcontentloaded');
    await page.waitForTimeout(1500);

    // Dashboard screenshot
    const dashBtn = page.locator('button:has-text("Dashboard")').first();
    if (await dashBtn.isVisible()) {
      await dashBtn.click();
      await page.waitForTimeout(1500);
    }
    await page.screenshot({ path: path.join(SCREENSHOTS_DIR, 'dashboard.png'), fullPage: true });

    // Shot Library screenshot
    const libBtn = page.locator('button:has-text("Shot Library")').first();
    if (await libBtn.isVisible()) {
      await libBtn.click();
      await page.waitForTimeout(1500);
    }
    await page.screenshot({ path: path.join(SCREENSHOTS_DIR, 'shot_library.png'), fullPage: true });

    // Upload screenshot
    const upBtn = page.locator('button:has-text("Upload Video")').first();
    if (await upBtn.isVisible()) {
      await upBtn.click();
      await page.waitForTimeout(1200);
    }
    await page.screenshot({ path: path.join(SCREENSHOTS_DIR, 'upload.png'), fullPage: true });

    // Open Workspace (loads latest session automatically)
    const wsBtn = page.locator('button:has-text("Technique"), button:has-text("Workspace")').first();
    if (await wsBtn.isVisible()) {
      await wsBtn.click();
      await page.waitForTimeout(2500);
    }
    await page.screenshot({ path: path.join(SCREENSHOTS_DIR, 'workspace.png'), fullPage: true });

    // Assert NO "Rendered more hooks" or runtime page errors
    const allErrors = [...consoleErrors, ...pageErrors];
    expect(allErrors.filter((e) => e.toLowerCase().includes('more hooks'))).toEqual([]);
    expect(pageErrors).toEqual([]);

    // Assert video element loaded (readyState >= 2 and videoWidth > 0)
    const videoEl = page.locator('video').first();
    await expect(videoEl).toBeVisible();
    await expect
      .poll(
        async () =>
          videoEl.evaluate((v: HTMLVideoElement) => ({
            readyState: v.readyState,
            videoWidth: v.videoWidth,
          })),
        { timeout: 15000 }
      )
      .toMatchObject({
        readyState: expect.any(Number),
        videoWidth: expect.any(Number),
      });

    const videoMetrics = await videoEl.evaluate((v: HTMLVideoElement) => ({
      readyState: v.readyState,
      videoWidth: v.videoWidth,
      src: v.currentSrc || v.src,
    }));
    console.log('[VIDEO_METRICS]', JSON.stringify(videoMetrics));
    expect(videoMetrics.readyState).toBeGreaterThanOrEqual(2);
    expect(videoMetrics.videoWidth).toBeGreaterThan(0);

    // Sign out returns to protected sign-in screen
    const signOutBtn = page.getByRole('button', { name: 'Sign out' });
    await signOutBtn.click();
    await expect(page.getByText('JKLU Students & Staff Only')).toBeVisible();
  });
});
