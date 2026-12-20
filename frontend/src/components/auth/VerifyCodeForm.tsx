import React, { useState, useRef, useEffect } from 'react';
import { Loader2, MailCheck, ArrowLeft, RefreshCw } from 'lucide-react';
import { api, AuthUser } from '../../services/api';

interface VerifyCodeFormProps {
  email: string;
  onVerified: (token: string, user: AuthUser) => void;
  onBack: () => void;
}

export function VerifyCodeForm({ email, onVerified, onBack }: VerifyCodeFormProps) {
  const [digits, setDigits] = useState<string[]>(['', '', '', '', '', '']);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [resendTimer, setResendTimer] = useState(60);
  const [isResending, setIsResending] = useState(false);
  const inputRefs = useRef<Array<HTMLInputElement | null>>([]);

  useEffect(() => {
    inputRefs.current[0]?.focus();
  }, []);

  useEffect(() => {
    if (resendTimer <= 0) return;
    const t = setTimeout(() => setResendTimer((s) => s - 1), 1000);
    return () => clearTimeout(t);
  }, [resendTimer]);

  const handleChange = (index: number, raw: string) => {
    const cleaned = raw.replace(/\D/g, '');
    if (!cleaned) {
      const next = [...digits];
      next[index] = '';
      setDigits(next);
      return;
    }
    const next = [...digits];
    if (cleaned.length > 1) {
      // Handle paste across boxes
      const chars = cleaned.slice(0, 6).split('');
      chars.forEach((ch, offset) => {
        if (index + offset < 6) next[index + offset] = ch;
      });
      setDigits(next);
      const focusIdx = Math.min(5, index + chars.length);
      inputRefs.current[focusIdx]?.focus();
      return;
    }
    next[index] = cleaned;
    setDigits(next);
    if (index < 5) inputRefs.current[index + 1]?.focus();
  };

  const handleKeyDown = (index: number, e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Backspace' && !digits[index] && index > 0) {
      inputRefs.current[index - 1]?.focus();
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const code = digits.join('');
    if (code.length !== 6) {
      setError('Enter the full 6-digit verification code.');
      return;
    }
    setError(null);
    setInfo(null);
    setIsSubmitting(true);
    try {
      const res = await api.verifyEmail(email, code);
      onVerified(res.access_token, res.user);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Verification failed.');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleResend = async () => {
    if (resendTimer > 0 || isResending) return;
    setError(null);
    setInfo(null);
    setIsResending(true);
    try {
      const res = await api.resendCode(email);
      setInfo(res.message);
      setResendTimer(60);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Could not resend code.');
    } finally {
      setIsResending(false);
    }
  };

  return (
    <form onSubmit={handleSubmit} className="space-y-5">
      <div className="text-center space-y-2">
        <div className="w-11 h-11 rounded-2xl bg-[#7FEA35]/10 border border-[#7FEA35]/30 flex items-center justify-center mx-auto">
          <MailCheck className="w-5 h-5 text-[#7FEA35]" />
        </div>
        <h2 className="text-lg font-bold text-[#F5F5F5]">Check your JKLU email</h2>
        <p className="text-xs text-[#A5A9AD]">
          We sent a 6-digit code to <span className="text-[#F5F5F5] font-mono">{email}</span>.
          It expires in 10 minutes.
        </p>
      </div>

      <div className="flex justify-center gap-2">
        {digits.map((d, i) => (
          <input
            key={i}
            ref={(el) => {
              inputRefs.current[i] = el;
            }}
            type="text"
            inputMode="numeric"
            autoComplete="one-time-code"
            maxLength={6}
            value={d}
            aria-label={`Verification digit ${i + 1}`}
            onChange={(e) => handleChange(i, e.target.value)}
            onKeyDown={(e) => handleKeyDown(i, e)}
            className="w-11 h-12 text-center text-lg font-mono font-bold rounded-xl bg-[#0D0F11] border border-[#303438] text-[#F5F5F5] focus:outline-none focus:border-[#7FEA35] focus:ring-1 focus:ring-[#7FEA35]/50"
          />
        ))}
      </div>

      {error && (
        <div className="text-xs text-red-400 bg-red-500/10 border border-red-500/30 rounded-xl px-3 py-2">
          {error}
        </div>
      )}
      {info && (
        <div className="text-xs text-[#7FEA35] bg-[#7FEA35]/10 border border-[#7FEA35]/30 rounded-xl px-3 py-2">
          {info}
        </div>
      )}

      <button
        type="submit"
        disabled={isSubmitting}
        className="w-full h-11 rounded-xl bg-[#7FEA35] hover:bg-[#8ef348] text-[#050505] font-bold text-sm flex items-center justify-center gap-2 transition disabled:opacity-60 cursor-pointer"
      >
        {isSubmitting && <Loader2 className="w-4 h-4 animate-spin" />}
        <span>Verify & Sign in</span>
      </button>

      <div className="flex items-center justify-between text-xs pt-1">
        <button
          type="button"
          onClick={onBack}
          className="inline-flex items-center gap-1 text-[#A5A9AD] hover:text-[#F5F5F5] cursor-pointer"
        >
          <ArrowLeft className="w-3.5 h-3.5" />
          <span>Back</span>
        </button>

        <button
          type="button"
          disabled={resendTimer > 0 || isResending}
          onClick={handleResend}
          className="inline-flex items-center gap-1 text-[#7FEA35] hover:underline disabled:text-[#666B70] disabled:no-underline cursor-pointer"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${isResending ? 'animate-spin' : ''}`} />
          <span>{resendTimer > 0 ? `Resend in ${resendTimer}s` : 'Resend code'}</span>
        </button>
      </div>
    </form>
  );
}
