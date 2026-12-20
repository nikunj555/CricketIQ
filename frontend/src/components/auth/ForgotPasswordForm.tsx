import React, { useState } from 'react';
import { Loader2, ArrowLeft, KeyRound, CheckCircle2 } from 'lucide-react';
import { api } from '../../services/api';

interface ForgotPasswordFormProps {
  initialEmail?: string;
  onDone: () => void;
  onBack: () => void;
}

export function ForgotPasswordForm({ initialEmail = '', onDone, onBack }: ForgotPasswordFormProps) {
  const [step, setStep] = useState<'request' | 'reset' | 'done'>('request');
  const [email, setEmail] = useState(initialEmail);
  const [code, setCode] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const handleRequest = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setIsSubmitting(true);
    try {
      await api.forgotPassword(email.trim().toLowerCase());
      setStep('reset');
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Request failed.');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleReset = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setIsSubmitting(true);
    try {
      await api.resetPassword(email.trim().toLowerCase(), code.trim(), newPassword);
      setStep('done');
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Could not reset password.');
    } finally {
      setIsSubmitting(false);
    }
  };

  if (step === 'done') {
    return (
      <div className="text-center space-y-4 py-2">
        <div className="w-11 h-11 rounded-2xl bg-[#7FEA35]/10 border border-[#7FEA35]/30 flex items-center justify-center mx-auto">
          <CheckCircle2 className="w-5 h-5 text-[#7FEA35]" />
        </div>
        <h2 className="text-lg font-bold text-[#F5F5F5]">Password updated</h2>
        <p className="text-xs text-[#A5A9AD]">
          All older sessions were signed out. Sign in with your new password.
        </p>
        <button
          type="button"
          onClick={onDone}
          className="w-full h-11 rounded-xl bg-[#7FEA35] hover:bg-[#8ef348] text-[#050505] font-bold text-sm cursor-pointer"
        >
          Back to Sign in
        </button>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="text-center space-y-1.5">
        <div className="w-11 h-11 rounded-2xl bg-[#7FEA35]/10 border border-[#7FEA35]/30 flex items-center justify-center mx-auto">
          <KeyRound className="w-5 h-5 text-[#7FEA35]" />
        </div>
        <h2 className="text-lg font-bold text-[#F5F5F5]">Reset password</h2>
        <p className="text-xs text-[#A5A9AD]">
          {step === 'request'
            ? 'Enter your @jklu.edu.in email to receive a 6-digit reset code.'
            : `Enter the code sent to ${email} and choose a new password.`}
        </p>
      </div>

      {step === 'request' ? (
        <form onSubmit={handleRequest} className="space-y-4">
          <div className="space-y-1.5">
            <label className="text-xs font-medium text-[#D1D5DB]">JKLU Email</label>
            <input
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="name@jklu.edu.in"
              className="w-full h-11 px-3.5 rounded-xl bg-[#0D0F11] border border-[#303438] text-sm text-[#F5F5F5] focus:outline-none focus:border-[#7FEA35]"
            />
          </div>
          {error && (
            <div className="text-xs text-red-400 bg-red-500/10 border border-red-500/30 rounded-xl px-3 py-2">
              {error}
            </div>
          )}
          <button
            type="submit"
            disabled={isSubmitting}
            className="w-full h-11 rounded-xl bg-[#7FEA35] hover:bg-[#8ef348] text-[#050505] font-bold text-sm flex items-center justify-center gap-2 cursor-pointer disabled:opacity-60"
          >
            {isSubmitting && <Loader2 className="w-4 h-4 animate-spin" />}
            <span>Send reset code</span>
          </button>
        </form>
      ) : (
        <form onSubmit={handleReset} className="space-y-4">
          <div className="space-y-1.5">
            <label className="text-xs font-medium text-[#D1D5DB]">6-digit Code</label>
            <input
              type="text"
              required
              inputMode="numeric"
              maxLength={6}
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))}
              placeholder="123456"
              className="w-full h-11 px-3.5 rounded-xl bg-[#0D0F11] border border-[#303438] text-sm font-mono tracking-widest text-[#F5F5F5] focus:outline-none focus:border-[#7FEA35]"
            />
          </div>
          <div className="space-y-1.5">
            <label className="text-xs font-medium text-[#D1D5DB]">New Password</label>
            <input
              type="password"
              required
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              placeholder="At least 8 characters, letter + digit"
              className="w-full h-11 px-3.5 rounded-xl bg-[#0D0F11] border border-[#303438] text-sm text-[#F5F5F5] focus:outline-none focus:border-[#7FEA35]"
            />
          </div>
          {error && (
            <div className="text-xs text-red-400 bg-red-500/10 border border-red-500/30 rounded-xl px-3 py-2">
              {error}
            </div>
          )}
          <button
            type="submit"
            disabled={isSubmitting}
            className="w-full h-11 rounded-xl bg-[#7FEA35] hover:bg-[#8ef348] text-[#050505] font-bold text-sm flex items-center justify-center gap-2 cursor-pointer disabled:opacity-60"
          >
            {isSubmitting && <Loader2 className="w-4 h-4 animate-spin" />}
            <span>Reset password</span>
          </button>
        </form>
      )}

      <button
        type="button"
        onClick={onBack}
        className="inline-flex items-center gap-1 text-xs text-[#A5A9AD] hover:text-[#F5F5F5] cursor-pointer"
      >
        <ArrowLeft className="w-3.5 h-3.5" />
        <span>Back to Sign in</span>
      </button>
    </div>
  );
}
