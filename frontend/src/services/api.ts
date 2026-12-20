import {
  AnalysisResult,
  ComparisonResult,
  ModelEvaluationReport,
  ReferenceShotMeta,
  SessionListResponse,
  VideoProcessingStatus,
  LiveFrameRequest,
  LivePoseState,
  LiveAttemptPayload,
  LiveAttemptFeedback,
  CricketShot,
  ShotListResponse,
  LearningVideo,
} from '../types/cricket';

const isVercelHost =
  typeof window !== 'undefined' && window.location.hostname.includes('vercel.app');

function resolveApiBase(): string {
  const envUrl = (
    import.meta.env.VITE_API_BASE ||
    import.meta.env.VITE_API_BASE_URL ||
    ''
  ).trim();

  let base = envUrl;
  if (!base) {
    if (isVercelHost) {
      base = 'https://cricketiq-v17s.onrender.com/api';
    } else if (typeof window !== 'undefined') {
      base = `${window.location.origin}/api`;
    } else {
      base = 'http://127.0.0.1:8000/api';
    }
  }

  base = base.replace(/\/+$/, '');
  if (!base.endsWith('/api')) {
    base = `${base}/api`;
  }
  return base;
}

const API_BASE = resolveApiBase();

export const TOKEN_KEY = 'cricketiq_auth_token';

export interface AuthUser {
  id: string;
  email: string;
  full_name: string;
  roll_no?: string | null;
  is_verified: boolean;
  created_at?: string | null;
  last_login_at?: string | null;
}

export function getAuthToken(): string | null {
  try {
    return typeof localStorage !== 'undefined' ? localStorage.getItem(TOKEN_KEY) : null;
  } catch {
    return null;
  }
}

export function setAuthToken(token: string): void {
  try {
    if (typeof localStorage !== 'undefined') localStorage.setItem(TOKEN_KEY, token);
  } catch {
    // ignore storage quota errors
  }
}

export function clearAuthToken(): void {
  try {
    if (typeof localStorage !== 'undefined') localStorage.removeItem(TOKEN_KEY);
  } catch {
    // ignore
  }
}

type UnauthorizedHandler = (message: string) => void;
let unauthorizedHandler: UnauthorizedHandler | null = null;

export function setUnauthorizedHandler(fn: UnauthorizedHandler | null): void {
  unauthorizedHandler = fn;
}

async function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function apiFetch(input: string, init?: RequestInit, retries: number = 2): Promise<Response> {
  const method = (init?.method || 'GET').toUpperCase();
  const isIdempotentGet = method === 'GET' || method === 'HEAD';
  const isAuthEndpoint = typeof input === 'string' && input.includes('/api/auth/');
  const isHealthCheck = typeof input === 'string' && input.includes('/health');
  const isUpload =
    typeof input === 'string' &&
    (input.includes('/video/upload') || input.includes('/inspect-strikers'));
  // R6: Never auto-retry POST uploads or non-idempotent requests
  const maxAttempts = isIdempotentGet ? retries : 0;
  // Health checks allow up to 30s
  const timeoutMs = isHealthCheck ? 30000 : (isUpload ? 300000 : 45000);

  const token = getAuthToken();
  const mergedHeaders = new Headers(init?.headers || {});
  if (token && !mergedHeaders.has('Authorization')) {
    mergedHeaders.set('Authorization', `Bearer ${token}`);
  }

  let lastError: unknown;

  for (let attempt = 0; attempt <= maxAttempts; attempt++) {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), timeoutMs);

    try {
      const fetchInit: RequestInit = {
        ...init,
        headers: mergedHeaders,
        signal: init?.signal || controller.signal,
      };
      const response = await fetch(input, fetchInit);
      clearTimeout(timeoutId);

      // Clear token and notify app on 401 for protected endpoints
      if (response.status === 401 && !isAuthEndpoint && token) {
        clearAuthToken();
        if (unauthorizedHandler) {
          unauthorizedHandler('Your session expired. Please sign in again.');
        }
      }

      // Retry transient 502/503/504 only on idempotent GETs
      if (
        isIdempotentGet &&
        (response.status === 502 || response.status === 503 || response.status === 504) &&
        attempt < maxAttempts
      ) {
        await delay(800 * (attempt + 1));
        continue;
      }
      return response;
    } catch (err: unknown) {
      clearTimeout(timeoutId);
      lastError = err;
      const errorObj = err as { name?: string; message?: string };
      const isNetworkError =
        errorObj?.name === 'TypeError' ||
        errorObj?.message?.includes('Failed to fetch') ||
        errorObj?.message?.includes('NetworkError');

      if (isIdempotentGet && isNetworkError && attempt < maxAttempts && errorObj?.name !== 'AbortError') {
        await delay(500 * (attempt + 1));
        continue;
      }

      if (errorObj?.name === 'AbortError') {
        throw new Error(
          `Request timed out after ${Math.round(timeoutMs / 1000)}s waiting for backend response.`
        );
      }
      if (isNetworkError) {
        throw new Error(
          `Backend server is unreachable at ${API_BASE}. Please verify that the backend is running.`
        );
      }
      throw err;
    }
  }

  throw lastError;
}

async function parseErrorDetail(res: Response, fallback: string): Promise<string> {
  try {
    const data = await res.json();
    if (typeof data?.detail === 'string') return data.detail;
    if (typeof data?.message === 'string') return data.message;
  } catch {
    // ignore JSON parse failure
  }
  return fallback;
}

export const api = {
  async getHealth() {
    const res = await apiFetch(`${API_BASE}/health`);
    if (!res.ok) throw new Error('Health check failed');
    return res.json();
  },

  async uploadVideo(
    formData: FormData,
    onProgress?: (percent: number, loaded: number, total: number) => void
  ): Promise<{ session_id: string; message: string; original_filename: string; processing_status: string }> {
    if (typeof XMLHttpRequest !== 'undefined') {
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open('POST', `${API_BASE}/video/upload`);
        const token = getAuthToken();
        if (token) {
          xhr.setRequestHeader('Authorization', `Bearer ${token}`);
        }
        // 0 = no arbitrary timeout abort on upload stream; background processing runs asynchronously
        xhr.timeout = 0;

        if (xhr.upload && onProgress) {
          xhr.upload.onprogress = (event) => {
            if (event.lengthComputable && event.total > 0) {
              const percent = Math.min(100, Math.round((event.loaded / event.total) * 100));
              onProgress(percent, event.loaded, event.total);
            }
          };
        }

        xhr.onload = () => {
          if (xhr.status >= 200 && xhr.status < 300) {
            try {
              const json = JSON.parse(xhr.responseText);
              resolve(json);
            } catch {
              resolve({
                session_id: '',
                message: 'Video uploaded successfully',
                original_filename: '',
                processing_status: 'queued',
              });
            }
          } else {
            let errorMsg = '';
            try {
              const err = JSON.parse(xhr.responseText);
              if (typeof err.detail === 'string') {
                errorMsg = err.detail;
              } else if (Array.isArray(err.detail)) {
                errorMsg = err.detail.map((d: any) => d.msg || d.type || JSON.stringify(d)).join('; ');
              } else if (err.message) {
                errorMsg = err.message;
              } else if (err.error) {
                errorMsg = err.error;
              }
            } catch {
              if (xhr.status === 413) {
                errorMsg = 'Video file exceeds upload size limit (max 150MB). Please select a shorter or compressed clip.';
              } else if (xhr.status === 502 || xhr.status === 503) {
                errorMsg = 'Backend AI service is starting up on the server. Please wait 15-30 seconds and retry.';
              } else if (xhr.status === 504) {
                errorMsg = 'Gateway timeout: video upload took too long or network connection was interrupted.';
              }
            }
            reject(new Error(errorMsg || `Upload failed with status ${xhr.status} (${xhr.statusText || 'Error'})`));
          }
        };

        xhr.onerror = () => {
          reject(new Error('Backend server unreachable. Please verify the backend is running at http://127.0.0.1:8000.'));
        };

        xhr.ontimeout = () => {
          reject(new Error('Video upload timed out. Connection to backend was lost or too slow.'));
        };

        xhr.send(formData);
      });
    }

    const res = await apiFetch(`${API_BASE}/video/upload`, {
      method: 'POST',
      body: formData,
    });
    if (!res.ok) {
      let errorMsg = '';
      try {
        const err = await res.json();
        if (typeof err.detail === 'string') {
          errorMsg = err.detail;
        } else if (Array.isArray(err.detail)) {
          errorMsg = err.detail.map((d: any) => d.msg || d.type || JSON.stringify(d)).join('; ');
        } else if (err.message) {
          errorMsg = err.message;
        } else if (err.error) {
          errorMsg = err.error;
        }
      } catch {
        const text = await res.text().catch(() => '');
        if (text && text.length < 200 && !text.includes('<!DOCTYPE')) {
          errorMsg = text;
        } else if (res.status === 413) {
          errorMsg = 'Video file exceeds upload size limit (max 150MB). Please select a shorter or compressed clip.';
        } else if (res.status === 502 || res.status === 503) {
          errorMsg = 'Backend AI service is starting up on the server. Please wait 15-30 seconds and retry.';
        } else if (res.status === 504) {
          errorMsg = 'Gateway timeout: video upload took too long or network connection was interrupted.';
        }
      }
      throw new Error(errorMsg || `Upload failed with status ${res.status} (${res.statusText || 'Error'})`);
    }
    return res.json();
  },

  async inspectStrikers(formData: FormData) {
    const res = await apiFetch(`${API_BASE}/video/inspect-strikers`, {
      method: 'POST',
      body: formData,
    });
    if (!res.ok) {
      let errorMsg = '';
      try {
        const err = await res.json();
        if (typeof err.detail === 'string') {
          errorMsg = err.detail;
        } else if (Array.isArray(err.detail)) {
          errorMsg = err.detail.map((d: any) => d.msg || JSON.stringify(d)).join('; ');
        }
      } catch {}
      throw new Error(errorMsg || `Striker inspection failed (${res.status})`);
    }
    return res.json();
  },

  async getProcessingStatus(sessionId: string): Promise<VideoProcessingStatus> {
    const res = await apiFetch(`${API_BASE}/video/status/${sessionId}`);
    if (!res.ok) throw new Error('Failed to fetch processing status');
    return res.json();
  },

  async selectStriker(sessionId: string, trackId: number) {
    const res = await apiFetch(`${API_BASE}/video/session/${sessionId}/select-striker?track_id=${trackId}`, {
      method: 'POST',
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: 'Failed to select striker' }));
      throw new Error(err.detail || 'Failed to select striker');
    }
    return res.json();
  },

  async getAnalysis(sessionId: string): Promise<AnalysisResult> {
    const res = await apiFetch(`${API_BASE}/analysis/${sessionId}`);
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: 'Analysis not found' }));
      throw new Error(err.detail || 'Failed to fetch analysis');
    }
    return res.json();
  },

  async listSessions(limit = 50, shotType?: string, category?: string): Promise<SessionListResponse> {
    const params = new URLSearchParams();
    params.set('limit', limit.toString());
    if (shotType && shotType !== 'All') params.set('shot_type', shotType);
    if (category && category !== 'All') params.set('category', category);
    const res = await apiFetch(`${API_BASE}/sessions?${params.toString()}`);
    if (!res.ok) throw new Error('Failed to fetch session list');
    return res.json();
  },

  /* =========================================================================
     Shot Library Endpoints
     ========================================================================= */

  async getShots(category?: string, search?: string, referenceOnly = false): Promise<ShotListResponse> {
    const params = new URLSearchParams();
    if (category && category !== 'All' && category !== 'All Shots') {
      params.set('category', category);
    }
    if (search && search.trim()) {
      params.set('search', search.trim());
    }
    if (referenceOnly) {
      params.set('reference_only', 'true');
    }
    const queryString = params.toString() ? `?${params.toString()}` : '';
    const res = await apiFetch(`${API_BASE}/shots${queryString}`);
    if (!res.ok) throw new Error('Failed to fetch shot library');
    return res.json();
  },

  async getShot(idOrSlug: string): Promise<CricketShot> {
    const res = await apiFetch(`${API_BASE}/shots/${encodeURIComponent(idOrSlug)}`);
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: 'Shot not found' }));
      throw new Error(err.detail || 'Failed to fetch shot details');
    }
    return res.json();
  },

  async getShotVideos(idOrSlug: string): Promise<LearningVideo[]> {
    const res = await apiFetch(`${API_BASE}/shots/${encodeURIComponent(idOrSlug)}/videos`);
    if (!res.ok) {
      return [];
    }
    return res.json();
  },

  async getShotReference(idOrSlug: string) {
    const res = await apiFetch(`${API_BASE}/reference/shots/${encodeURIComponent(idOrSlug)}`);
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: 'Reference not found' }));
      throw new Error(err.detail || 'Failed to fetch shot reference');
    }
    return res.json();
  },

  async uploadCustomReference(formData: FormData) {
    const res = await apiFetch(`${API_BASE}/reference/upload`, {
      method: 'POST',
      body: formData,
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: 'Upload failed' }));
      throw new Error(err.detail || 'Failed to upload reference video');
    }
    return res.json();
  },

  async confirmShotType(sessionId: string, confirmedShotType: string) {
    const res = await apiFetch(`${API_BASE}/sessions/${sessionId}/confirm-shot`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirmed_shot_type: confirmedShotType }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: 'Failed to confirm shot' }));
      throw new Error(err.detail || 'Failed to confirm shot');
    }
    return res.json();
  },

  async reanalyzeShot(sessionId: string, shotType: string, lang = 'en'): Promise<AnalysisResult> {
    const res = await apiFetch(`${API_BASE}/analysis/${sessionId}/reanalyze`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ shot_type: shotType, lang }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: 'Failed to re-analyse shot' }));
      throw new Error(err.detail || 'Failed to re-analyse shot');
    }
    return res.json();
  },

  async deleteSession(sessionId: string) {
    const res = await apiFetch(`${API_BASE}/sessions/${sessionId}`, {
      method: 'DELETE',
    });
    if (!res.ok) throw new Error('Failed to delete session');
    return res.json();
  },

  async listReferences(): Promise<ReferenceShotMeta[]> {
    const res = await apiFetch(`${API_BASE}/comparison/references`);
    if (!res.ok) throw new Error('Failed to fetch reference benchmarks');
    return res.json();
  },

  async compare(
    sessionId: string,
    referenceId?: string,
    targetSessionId?: string
  ): Promise<ComparisonResult> {
    const res = await apiFetch(`${API_BASE}/comparison/compare`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        session_id: sessionId,
        reference_id: referenceId,
        target_session_id: targetSessionId,
      }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: 'Comparison failed' }));
      throw new Error(err.detail || 'Failed to compare sessions');
    }
    return res.json();
  },

  async getEvaluationReport(): Promise<ModelEvaluationReport> {
    const res = await apiFetch(`${API_BASE}/evaluation/report`);
    if (!res.ok) throw new Error('Failed to fetch model evaluation report');
    return res.json();
  },

  /* =========================================================================
     Live Batting Coach Endpoints
     ========================================================================= */

  async processLiveFrame(payload: LiveFrameRequest): Promise<LivePoseState> {
    const res = await apiFetch(`${API_BASE}/live/process-frame`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error('Live frame processing failed');
    return res.json();
  },

  async analyzeLiveAttempt(payload: LiveAttemptPayload): Promise<LiveAttemptFeedback> {
    const res = await apiFetch(`${API_BASE}/live/analyze-attempt`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error('Live attempt analysis failed');
    return res.json();
  },

  async getLiveSessionAttempts(sessionId: string): Promise<LiveAttemptFeedback[]> {
    const res = await apiFetch(`${API_BASE}/live/session/${sessionId}/attempts`);
    if (!res.ok) throw new Error('Failed to fetch live session attempts');
    return res.json();
  },

  /* =========================================================================
     Biomechanical Progress Tracking Endpoints
     ========================================================================= */

  async getProgressSummary(limit = 200) {
    const res = await apiFetch(`${API_BASE}/progress/summary?limit=${limit}`);
    if (!res.ok) throw new Error('Failed to fetch progress summary');
    return res.json();
  },

  async getProgressShots(): Promise<string[]> {
    const res = await apiFetch(`${API_BASE}/progress/shots`);
    if (!res.ok) throw new Error('Failed to fetch available progress shots');
    return res.json();
  },

  async getShotProgress(shotType: string, limit = 50) {
    const res = await apiFetch(`${API_BASE}/progress/shots/${encodeURIComponent(shotType)}?limit=${limit}`);
    if (!res.ok) throw new Error(`Failed to fetch progress trend for ${shotType}`);
    return res.json();
  },

  /* =========================================================================
     JKLU Authentication & Signed Media URLs
     ========================================================================= */

  async signup(payload: { full_name: string; email: string; password: string; roll_no?: string }) {
    const res = await apiFetch(`${API_BASE}/auth/signup`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error(await parseErrorDetail(res, 'Sign up failed.'));
    return res.json() as Promise<{ message: string }>;
  },

  async verifyEmail(email: string, code: string) {
    const res = await apiFetch(`${API_BASE}/auth/verify-email`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, code }),
    });
    if (!res.ok) throw new Error(await parseErrorDetail(res, 'Verification failed.'));
    return res.json() as Promise<{ access_token: string; token_type: string; user: AuthUser }>;
  },

  async resendCode(email: string) {
    const res = await apiFetch(`${API_BASE}/auth/resend-code`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email }),
    });
    if (!res.ok) throw new Error(await parseErrorDetail(res, 'Could not resend code.'));
    return res.json() as Promise<{ message: string }>;
  },

  async login(email: string, password: string) {
    const res = await apiFetch(`${API_BASE}/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password }),
    });
    if (!res.ok) {
      const detail = await parseErrorDetail(res, 'Invalid email or password');
      const err = new Error(detail) as Error & { status?: number };
      err.status = res.status;
      throw err;
    }
    return res.json() as Promise<{ access_token: string; token_type: string; user: AuthUser }>;
  },

  async forgotPassword(email: string) {
    const res = await apiFetch(`${API_BASE}/auth/forgot-password`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email }),
    });
    if (!res.ok) throw new Error(await parseErrorDetail(res, 'Request failed.'));
    return res.json() as Promise<{ message: string }>;
  },

  async resetPassword(email: string, code: string, new_password: string) {
    const res = await apiFetch(`${API_BASE}/auth/reset-password`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, code, new_password }),
    });
    if (!res.ok) throw new Error(await parseErrorDetail(res, 'Password reset failed.'));
    return res.json() as Promise<{ message: string }>;
  },

  async getMe(): Promise<AuthUser> {
    const res = await apiFetch(`${API_BASE}/auth/me`);
    if (!res.ok) throw new Error(await parseErrorDetail(res, 'Unauthorized'));
    return res.json();
  },

  async changePassword(old_password: string, new_password: string) {
    const res = await apiFetch(`${API_BASE}/auth/change-password`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ old_password, new_password }),
    });
    if (!res.ok) throw new Error(await parseErrorDetail(res, 'Could not change password.'));
    return res.json() as Promise<{ message: string }>;
  },

  async deleteAccount(password: string) {
    const res = await apiFetch(`${API_BASE}/auth/me`, {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password }),
    });
    if (!res.ok) throw new Error(await parseErrorDetail(res, 'Could not delete account.'));
    return res.json() as Promise<{ message: string }>;
  },

  async signMediaUrl(kind: 'original' | 'annotated' | 'thumbnail', name: string): Promise<string> {
    const res = await apiFetch(
      `${API_BASE}/media/sign?kind=${encodeURIComponent(kind)}&name=${encodeURIComponent(name)}`
    );
    if (!res.ok) throw new Error(await parseErrorDetail(res, 'Video expired or not found.'));
    const data = await res.json();
    return api.getVideoUrl(data.url);
  },

  getWebSocketUrl(sessionId: string): string {
    const token = getAuthToken();
    const q = token ? `?token=${encodeURIComponent(token)}` : '';
    if (typeof window !== 'undefined') {
      const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const host = API_BASE.startsWith('http')
        ? new URL(API_BASE).host
        : window.location.host;
      return `${wsProtocol}//${host}/api/live/ws/${sessionId}${q}`;
    }
    return `ws://127.0.0.1:8000/api/live/ws/${sessionId}${q}`;
  },

  getVideoUrl(path: string | null | undefined): string {
    if (!path) return '';
    if (path.startsWith('http')) return path;
    const cleanPath = path.startsWith('/') ? path : `/${path}`;
    if (typeof window !== 'undefined') {
      const host = API_BASE.startsWith('http') ? new URL(API_BASE).origin : window.location.origin;
      return `${host}${cleanPath}`;
    }
    return `http://127.0.0.1:8000${cleanPath}`;
  },
};
