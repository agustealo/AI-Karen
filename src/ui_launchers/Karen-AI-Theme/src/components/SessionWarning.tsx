"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, RefreshCw } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { apiClient } from "@/lib/api";
import { authService } from "@/lib/auth";

interface SessionWarningProps {
  onExtendSession?: () => void;
}

export default function SessionWarning({ onExtendSession }: SessionWarningProps) {
  const [expiry, setExpiry] = useState<number | null>(null);
  const [now, setNow] = useState(Date.now());
  const [refreshing, setRefreshing] = useState(false);
  const [failed, setFailed] = useState(false);
  const inFlight = useRef(false);
  const mounted = useRef(false);
  const lastAttempt = useRef(0);

  const extend = useCallback(async (manual = false) => {
    if (inFlight.current || (!manual && Date.now() - lastAttempt.current < 60_000)) return;
    inFlight.current = true;
    lastAttempt.current = Date.now();
    setRefreshing(true);
    try {
      // The existing auth owner coordinates refresh-token rotation across tabs.
      await authService.refreshToken();
      if (!mounted.current) return;
      setExpiry(null);
      setFailed(false);
      onExtendSession?.();
    } catch {
      if (mounted.current) setFailed(true);
    } finally {
      inFlight.current = false;
      if (mounted.current) setRefreshing(false);
    }
  }, [onExtendSession]);

  useEffect(() => {
    mounted.current = true;
    const observe = (seconds: number | null) => {
      if (seconds === null || !Number.isFinite(seconds) || seconds <= 0) return;
      if (seconds > 600) return;
      setExpiry(Date.now() + seconds * 1000);
      void extend();
    };
    const check = async () => {
      try {
        const status = await apiClient.checkSessionStatus();
        if (!mounted.current) return;
        if (!status.isValid) setExpiry(null);
        else if (status.shouldShowWarning) observe(status.timeUntilExpiry);
        else { setExpiry(null); setFailed(false); }
      } catch {
        // A status check cannot establish a new expiry or invalidate a session.
      }
    };
    const warning = (event: Event) => {
      const seconds = (event as CustomEvent<{ timeUntilExpiry?: number }>).detail?.timeUntilExpiry;
      if (typeof seconds === "number") observe(seconds);
    };
    const resume = () => { if (!document.hidden) void check(); };
    window.addEventListener("sessionWarning", warning);
    window.addEventListener("focus", resume);
    document.addEventListener("visibilitychange", resume);
    void check();
    const timer = window.setInterval(() => { setNow(Date.now()); void check(); }, 60_000);
    return () => {
      mounted.current = false;
      window.clearInterval(timer);
      window.removeEventListener("sessionWarning", warning);
      window.removeEventListener("focus", resume);
      document.removeEventListener("visibilitychange", resume);
    };
  }, [extend]);

  useEffect(() => {
    if (!failed) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [failed]);

  if (!failed || expiry === null) return null;
  const seconds = Math.max(0, Math.ceil((expiry - now) / 1000));
  return (
    <Alert className="border-amber-200 bg-amber-50/50 dark:border-amber-800 dark:bg-amber-950/50">
      <AlertTriangle className="h-4 w-4 text-amber-600" />
      <AlertDescription className="flex items-center justify-between gap-2">
        <span>Session renewal is temporarily unavailable. {Math.floor(seconds / 60)}m {seconds % 60}s remaining.</span>
        <Button variant="outline" size="sm" disabled={refreshing} onClick={() => void extend(true)}>
          <RefreshCw className={refreshing ? "mr-2 h-3 w-3 animate-spin" : "mr-2 h-3 w-3"} />
          Retry renewal
        </Button>
      </AlertDescription>
    </Alert>
  );
}
