import React, { createContext, useContext, useState, useEffect, useCallback } from 'react';
import {
  api,
  AuthUser,
  getAuthToken,
  setAuthToken,
  clearAuthToken,
  setUnauthorizedHandler,
} from '../services/api';

interface AuthContextValue {
  user: AuthUser | null;
  token: string | null;
  isLoading: boolean;
  authNotice: string | null;
  setAuthNotice: (msg: string | null) => void;
  setSession: (token: string, user: AuthUser) => void;
  signOut: (notice?: string) => void;
  refreshUser: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [token, setToken] = useState<string | null>(() => getAuthToken());
  const [isLoading, setIsLoading] = useState<boolean>(() => Boolean(getAuthToken()));
  const [authNotice, setAuthNotice] = useState<string | null>(null);

  const signOut = useCallback((notice?: string) => {
    clearAuthToken();
    setToken(null);
    setUser(null);
    if (notice) setAuthNotice(notice);
  }, []);

  const setSession = useCallback((newToken: string, newUser: AuthUser) => {
    setAuthToken(newToken);
    setToken(newToken);
    setUser(newUser);
    setAuthNotice(null);
  }, []);

  const refreshUser = useCallback(async () => {
    const existing = getAuthToken();
    if (!existing) {
      setUser(null);
      setToken(null);
      setIsLoading(false);
      return;
    }
    try {
      const me = await api.getMe();
      setToken(existing);
      setUser(me);
    } catch {
      clearAuthToken();
      setToken(null);
      setUser(null);
      setAuthNotice('Your session expired. Please sign in again.');
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    setUnauthorizedHandler((msg) => {
      signOut(msg);
    });
    return () => setUnauthorizedHandler(null);
  }, [signOut]);

  useEffect(() => {
    const existing = getAuthToken();
    if (!existing) {
      setIsLoading(false);
      return;
    }
    let cancelled = false;
    api
      .getMe()
      .then((me) => {
        if (!cancelled) {
          setToken(existing);
          setUser(me);
        }
      })
      .catch(() => {
        if (!cancelled) {
          clearAuthToken();
          setToken(null);
          setUser(null);
          setAuthNotice('Your session expired. Please sign in again.');
        }
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <AuthContext.Provider
      value={{
        user,
        token,
        isLoading,
        authNotice,
        setAuthNotice,
        setSession,
        signOut,
        refreshUser,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider');
  return ctx;
}
