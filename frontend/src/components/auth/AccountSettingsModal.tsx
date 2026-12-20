import React, { useState } from 'react';
import { X, Loader2, Shield, Trash2 } from 'lucide-react';
import { api } from '../../services/api';
import { useAuth } from '../../context/AuthContext';

interface AccountSettingsModalProps {
  isOpen: boolean;
  onClose: () => void;
}

export function AccountSettingsModal({ isOpen, onClose }: AccountSettingsModalProps) {
  const { user, signOut } = useAuth();
  const [oldPw, setOldPw] = useState('');
  const [newPw, setNewPw] = useState('');
  const [deletePw, setDeletePw] = useState('');
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (!isOpen || !user) return null;

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setMsg(null);
    setErr(null);
    setBusy(true);
    try {
      const res = await api.changePassword(oldPw, newPw);
      setMsg(res.message + ' Please sign in again.');
      setOldPw('');
      setNewPw('');
      setTimeout(() => signOut('Password changed. Please sign in again.'), 1200);
    } catch (e2: unknown) {
      setErr(e2 instanceof Error ? e2.message : 'Failed to change password.');
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!deletePw) return;
    setMsg(null);
    setErr(null);
    setBusy(true);
    try {
      await api.deleteAccount(deletePw);
      onClose();
      signOut('Your account and saved sessions have been deleted.');
    } catch (e2: unknown) {
      setErr(e2 instanceof Error ? e2.message : 'Failed to delete account.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="w-full max-w-md rounded-2xl bg-[#111417] border border-[#303438] p-6 space-y-5 shadow-2xl">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Shield className="w-4 h-4 text-[#7FEA35]" />
            <h2 className="text-sm font-bold text-[#F5F5F5]">Account Settings</h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1 rounded-lg text-[#A5A9AD] hover:text-white hover:bg-[#1E2226] cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="rounded-xl bg-[#0B0D0F] border border-[#24282C] p-3 text-xs space-y-0.5">
          <div className="font-semibold text-[#F5F5F5]">{user.full_name}</div>
          <div className="text-[#A5A9AD] font-mono">{user.email}</div>
          {user.roll_no && <div className="text-[#666B70] font-mono">Roll: {user.roll_no}</div>}
        </div>

        {msg && (
          <div className="text-xs text-[#7FEA35] bg-[#7FEA35]/10 border border-[#7FEA35]/30 rounded-xl px-3 py-2">
            {msg}
          </div>
        )}
        {err && (
          <div className="text-xs text-red-400 bg-red-500/10 border border-red-500/30 rounded-xl px-3 py-2">
            {err}
          </div>
        )}

        <form onSubmit={handleChangePassword} className="space-y-3 border-t border-[#24282C] pt-4">
          <h3 className="text-xs font-bold uppercase tracking-wider text-[#A5A9AD]">Change Password</h3>
          <input
            type="password"
            required
            placeholder="Current password"
            value={oldPw}
            onChange={(e) => setOldPw(e.target.value)}
            className="w-full h-10 px-3 rounded-xl bg-[#0D0F11] border border-[#303438] text-xs text-[#F5F5F5] focus:outline-none focus:border-[#7FEA35]"
          />
          <input
            type="password"
            required
            placeholder="New password (8+ chars, letter & digit)"
            value={newPw}
            onChange={(e) => setNewPw(e.target.value)}
            className="w-full h-10 px-3 rounded-xl bg-[#0D0F11] border border-[#303438] text-xs text-[#F5F5F5] focus:outline-none focus:border-[#7FEA35]"
          />
          <button
            type="submit"
            disabled={busy}
            className="w-full h-10 rounded-xl bg-[#7FEA35] hover:bg-[#8ef348] text-[#050505] font-bold text-xs flex items-center justify-center gap-2 cursor-pointer disabled:opacity-60"
          >
            {busy && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
            <span>Update password</span>
          </button>
        </form>

        <form onSubmit={handleDeleteAccount} className="space-y-3 border-t border-red-500/20 pt-4">
          <h3 className="text-xs font-bold uppercase tracking-wider text-red-400 flex items-center gap-1.5">
            <Trash2 className="w-3.5 h-3.5" />
            <span>Delete Account</span>
          </h3>
          <p className="text-[11px] text-[#A5A9AD]">
            This permanently deletes your account, session history, and uploaded videos.
          </p>
          <input
            type="password"
            required
            placeholder="Enter password to confirm"
            value={deletePw}
            onChange={(e) => setDeletePw(e.target.value)}
            className="w-full h-10 px-3 rounded-xl bg-[#0D0F11] border border-red-500/30 text-xs text-[#F5F5F5] focus:outline-none focus:border-red-500"
          />
          <button
            type="submit"
            disabled={busy}
            className="w-full h-10 rounded-xl bg-red-600 hover:bg-red-500 text-white font-bold text-xs cursor-pointer disabled:opacity-60"
          >
            Delete my account
          </button>
        </form>
      </div>
    </div>
  );
}
