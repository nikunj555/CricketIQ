import { Page, APIRequestContext, expect } from '@playwright/test';

export const TOKEN_KEY = 'cricketiq_auth_token';

/**
 * Create a verified test user via the dev-only OTP route (ENV=development)
 * and return { email, password, token }.
 */
export async function createVerifiedUserViaApi(
  request: APIRequestContext,
  baseUrl: string,
  suffix: string = String(Date.now())
): Promise<{ email: string; password: string; token: string }> {
  const email = `e2e_${suffix}_${Math.floor(Math.random() * 10000)}@jklu.edu.in`;
  const password = 'E2ePassword1';

  const signupRes = await request.post(`${baseUrl}/api/auth/signup`, {
    data: {
      full_name: 'E2E Test Batter',
      email,
      password,
      roll_no: '2023BTECH001',
    },
  });
  expect(signupRes.status(), await signupRes.text()).toBe(202);

  const otpRes = await request.get(`${baseUrl}/api/auth/dev-otp`, {
    params: { email },
  });
  expect(otpRes.status(), await otpRes.text()).toBe(200);
  const { code } = await otpRes.json();

  const verifyRes = await request.post(`${baseUrl}/api/auth/verify-email`, {
    data: { email, code },
  });
  expect(verifyRes.status(), await verifyRes.text()).toBe(200);
  const { access_token } = await verifyRes.json();

  return { email, password, token: access_token };
}

/**
 * Inject a valid JWT into localStorage before navigating so protected routes render directly.
 */
export async function injectAuthToken(page: Page, token: string): Promise<void> {
  await page.addInitScript(
    ({ key, val }) => {
      try {
        window.localStorage.setItem(key, val);
      } catch {
        // ignore
      }
    },
    { key: TOKEN_KEY, val: token }
  );
}

/**
 * Convenience helper for legacy e2e specs: create verified user and inject token into page.
 */
export async function signInTestUser(page: Page, request: APIRequestContext, baseUrl: string): Promise<{ email: string; password: string; token: string }> {
  const user = await createVerifiedUserViaApi(request, baseUrl);
  await injectAuthToken(page, user.token);
  return user;
}
