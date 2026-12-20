import React, { useState, useEffect } from 'react';
import { Eye, EyeOff, Loader2, Check, X, ShieldCheck } from 'lucide-react';
import { BrandLogo } from '../components/BrandLogo';
import { VerifyCodeForm } from '../components/auth/VerifyCodeForm';
import { ForgotPasswordForm } from '../components/auth/ForgotPasswordForm';
import { api, AuthUser } from '../services/api';
import { useAuth } from '../context/AuthContext';

function isValidJkluEmail(raw: string): boolean {
  const cleaned = raw.trim().toLowerCase();
  if (!cleaned || /\s/.test(cleaned)) return false;
  if ([...cleaned].some((ch) => ch.charCodeAt(0) > 127)) return false;
  const parts = cleaned.split('@');
  if (parts.length !== 2) return false;
  return Boolean(parts[0]) && parts[1] === 'jklu.edu.in';
}

export function AuthPage() {
  const { setSession, authNotice, setAuthNotice } = useAuth();
  const [mode, setMode] = useState<'login' | 'signup' | 'verify' | 'forgot'>('login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [fullName, setFullName] = useState('');
  const [rollNo, setRollNo] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [serverStatus, setServerStatus] = useState<'checking' | 'ready' | 'waking'>('checking');

  // Ping public /api/health so students see cold-start wake-up status
  useEffect(() => {
    let active = true;
    const timer = setTimeout(() => {
      if (active) setServerStatus((s) => (s === 'checking' ? 'waking' : s));
    }, 3000);
    api
      .getHealth()
      .then(() => {
        if (active) setServerStatus('ready');
      })
      .catch(() => {
        if (active) setServerStatus('waking');
      });
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, []);

  const rules = {
    length: password.length >= 8,
    letter: /[A-Za-z]/.test(password),
    digit: /\d/.test(password),
    notEmail: Boolean(password) && password.trim().toLowerCase() !== email.trim().toLowerCase(),
  };

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setAuthNotice(null);
    const cleaned = email.trim().toLowerCase();
    if (!isValidJkluEmail(cleaned)) {
      setError('Use your official @jklu.edu.in email address.');
      return;
    }
    setIsSubmitting(true);
    try {
      const res = await api.login(cleaned, password);
      setSession(res.access_token, res.user);
    } catch (err: unknown) {
      const e2 = err as Error & { status?: number };
      if (e2.status === 403 && e2.message.toLowerCase().includes('not_verified')) {
        setEmail(cleaned);
        setMode('verify');
        return;
      }
      setError(e2.message || 'Invalid email or password');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleSignup = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setAuthNotice(null);
    const cleaned = email.trim().toLowerCase();
    if (!isValidJkluEmail(cleaned)) {
      setError('Only @jklu.edu.in email addresses can create an account.');
      return;
    }
    if (!rules.length || !rules.letter || !rules.digit || !rules.notEmail) {
      setError('Please meet all password requirements below.');
      return;
    }
    setIsSubmitting(true);
    try {
      await api.signup({
        full_name: fullName.trim(),
        email: cleaned,
        password,
        roll_no: rollNo.trim() || undefined,
      });
      setEmail(cleaned);
      setMode('verify');
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Sign up failed.');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleVerified = (token: string, user: AuthUser) => {
    setSession(token, user);
  };

  return (
    <div className="min-h-screen bg-[#050505] text-slate-100 flex flex-col items-center justify-center px-4 py-10 relative">
      <div className="fixed inset-0 pointer-events-none bg-scanlines opacity-35 z-0" />

      <div className="w-full max-w-md relative z-10 space-y-5">
        <div className="flex flex-col items-center text-center space-y-2">
          <BrandLogo variant="navbar" />
          <div className="inline-flex items-center gap-1.5 text-[11px] font-mono px-2.5 py-1 rounded-full bg-[#111417] border border-[#303438] text-[#7FEA35]">
            <ShieldCheck className="w-3.5 h-3.5" />
            <span>JKLU Students & Staff Only</span>
          </div>
        </div>

        {serverStatus === 'waking' && (
          <div className="text-xs text-amber-300 bg-amber-500/10 border border-amber-500/30 rounded-xl px-3.5 py-2.5 text-center">
            Server is waking up, this can take up to a minute.
          </div>
        )}

        {authNotice && (
          <div className="text-xs text-amber-300 bg-amber-500/10 border border-amber-500/30 rounded-xl px-3.5 py-2.5 text-center">
            {authNotice}
          </div>
        )}

        <div className="rounded-2xl bg-[#111417]/95 border border-[#303438] p-6 shadow-2xl space-y-5">
          {mode === 'verify' && (
            <VerifyCodeForm
              email={email}
              onVerified={handleVerified}
              onBack={() => setMode('login')}
            />
          )}

          {mode === 'forgot' && (
            <ForgotPasswordForm
              initialEmail={email}
              onDone={() => setMode('login')}
              onBack={() => setMode('login')}
            />
          )}

          {(mode === 'login' || mode === 'signup') && (
            <>
              <div className="grid grid-cols-2 p-1 rounded-xl bg-[#0A0C0E] border border-[#24282C]">
                <button
                  type="button"
                  onClick={() => {
                    setMode('login');
                    setError(null);
                  }}
                  className={`h-9 rounded-lg text-xs font-bold transition cursor-pointer ${
                    mode === 'login'
                      ? 'bg-[#7FEA35] text-[#050505]'
                      : 'text-[#A5A9AD] hover:text-[#F5F5F5]'
                  }`}
                >
                  Sign in
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setMode('signup');
                    setError(null);
                  }}
                  className={`h-9 rounded-lg text-xs font-bold transition cursor-pointer ${
                    mode === 'signup'
                      ? 'bg-[#7FEA35] text-[#050505]'
                      : 'text-[#A5A9AD] hover:text-[#F5F5F5]'
                  }`}
                >
                  Create account
                </button>
              </div>

              <form onSubmit={mode === 'login' ? handleLogin : handleSignup} className="space-y-4">
                {mode === 'signup' && (
                  <>
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-[#D1D5DB]">Full name</label>
                      <input
                        type="text"
                        required
                        minLength={2}
                        value={fullName}
                        onChange={(e) => setFullName(e.target.value)}
                        placeholder="Nikunj Katta"
                        className="w-full h-11 px-3.5 rounded-xl bg-[#0D0F11] border border-[#303438] text-sm text-[#F5F5F5] focus:outline-none focus:border-[#7FEA35]"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-[#D1D5DB]">
                        Roll number <span className="text-[#666B70]">(optional)</span>
                      </label>
                      <input
                        type="text"
                        value={rollNo}
                        onChange={(e) => setRollNo(e.target.value)}
                        placeholder="2023BTECH001"
                        className="w-full h-11 px-3.5 rounded-xl bg-[#0D0F11] border border-[#303438] text-sm font-mono text-[#F5F5F5] focus:outline-none focus:border-[#7FEA35]"
                      />
                    </div>
                  </>
                )}

                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-[#D1D5DB]">JKLU email</label>
                  <input
                    type="email"
                    required
                    autoComplete="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="name@jklu.edu.in"
                    className="w-full h-11 px-3.5 rounded-xl bg-[#0D0F11] border border-[#303438] text-sm text-[#F5F5F5] focus:outline-none focus:border-[#7FEA35]"
                  />
                  <p className="text-[11px] text-[#666B70]">Use your @jklu.edu.in email</p>
                </div>

                <div className="space-y-1.5">
                  <div className="flex items-center justify-between">
                    <label className="text-xs font-medium text-[#D1D5DB]">Password</label>
                    {mode === 'login' && (
                      <button
                        type="button"
                        onClick={() => {
                          setMode('forgot');
                          setError(null);
                        }}
                        className="text-[11px] text-[#7FEA35] hover:underline cursor-pointer"
                      >
                        Forgot password?
                      </button>
                    )}
                  </div>
                  <div className="relative">
                    <input
                      type={showPassword ? 'text' : 'password'}
                      required
                      autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder="Enter your password"
                      className="w-full h-11 pl-3.5 pr-10 rounded-xl bg-[#0D0F11] border border-[#303438] text-sm text-[#F5F5F5] focus:outline-none focus:border-[#7FEA35]"
                    />
                    <button
                      type="button"
                      onClick={() => setShowPassword((s) => !s)}
                      aria-label={showPassword ? 'Hide password' : 'Show password'}
                      className="absolute right-3 top-1/2 -translate-y-1/2 text-[#A5A9AD] hover:text-white cursor-pointer"
                    >
                      {showPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                    </button>
                  </div>
                </div>

                {mode === 'signup' && (
                  <div className="rounded-xl bg-[#0A0C0E] border border-[#24282C] p-3 space-y-1.5 text-[11px]">
                    <div className="flex items-center gap-2">
                      {rules.length ? <Check className="w-3.5 h-3.5 text-[#7FEA35]" /> : <X className="w-3.5 h-3.5 text-[#666B70]" />}
                      <span className={rules.length ? 'text-[#D1D5DB]' : 'text-[#666B70]'}>At least 8 characters</span>
                    </div>
                    <div className="flex items-center gap-2">
                      {rules.letter ? <Check className="w-3.5 h-3.5 text-[#7FEA35]" /> : <X className="w-3.5 h-3.5 text-[#666B70]" />}
                      <span className={rules.letter ? 'text-[#D1D5DB]' : 'text-[#666B70]'}>At least one letter</span>
                    </div>
                    <div className="flex items-center gap-2">
                      {rules.digit ? <Check className="w-3.5 h-3.5 text-[#7FEA35]" /> : <X className="w-3.5 h-3.5 text-[#666B70]" />}
                      <span className={rules.digit ? 'text-[#D1D5DB]' : 'text-[#666B70]'}>At least one number</span>
                    </div>
                  </div>
                )}

                {error && (
                  <div className="text-xs text-red-400 bg-red-500/10 border border-red-500/30 rounded-xl px-3 py-2">
                    {error}
                  </div>
                )}

                <button
                  type="submit"
                  disabled={isSubmitting}
                  className="w-full h-11 rounded-xl bg-[#7FEA35] hover:bg-[#8ef348] text-[#050505] font-bold text-sm flex items-center justify-center gap-2 transition disabled:opacity-60 cursor-pointer"
                >
                  {isSubmitting && <Loader2 className="w-4 h-4 animate-spin" />}
                  <span>{mode === 'login' ? 'Sign in' : 'Send verification code'}</span>
                </button>
              </form>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
