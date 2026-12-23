"use client";

import React from "react";
import { apiClient, isCurrentApiPrincipalScope, type ApiPrincipalScope } from "@/lib/api";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

type Schedule = {
  id: string;
  type: string;
  targetId: string;
  schedule: string;
  timezone_id: string;
  enabled: boolean;
  nextRun: string;
};

type Props = {
  job: { id: string; name: string };
  scope: ApiPrincipalScope;
  onClose: () => void;
};

export function JobScheduleDialog({ job, scope, onClose }: Props) {
  const [time, setTime] = React.useState("07:00");
  const [zone, setZone] = React.useState(() => {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch { return ""; }
  });
  const [schedules, setSchedules] = React.useState<Schedule[] | null>(null);
  const [message, setMessage] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [uncertain, setUncertain] = React.useState(false);
  const pending = React.useRef(false);
  const mounted = React.useRef(true);
  React.useEffect(() => {
    mounted.current = true;
    let cancelled = false;
    void apiClient.get<Schedule[]>("/api/automation/cron", scope).then(rows => {
      if (!cancelled && isCurrentApiPrincipalScope(scope)) {
        if (!Array.isArray(rows)) throw new Error("Invalid schedule list");
        setSchedules(rows);
      }
    }).catch(() => {
      if (!cancelled && isCurrentApiPrincipalScope(scope)) setMessage("Schedules could not be verified. Close and reopen to retry.");
    });
    return () => { cancelled = true; mounted.current = false; };
  }, [scope]);

  const validTime = /^([01]\d|2[0-3]):[0-5]\d$/.test(time);
  let validZone = false;
  try { if (zone.trim()) { new Intl.DateTimeFormat("en", { timeZone: zone.trim() }); validZone = true; } } catch { /* Invalid IANA zone */ }
  const [hour, minute] = time.split(":").map(Number);
  const cron = validTime ? `${minute} ${hour} * * *` : "";
  const existing = (schedules || []).filter(row => ["Job", "Sequence"].includes(row.type) && row.targetId === job.id);
  const duplicate = existing.some(row => row.schedule === cron && row.timezone_id === zone.trim());
  const save = async () => {
    if (pending.current || uncertain || !schedules || !validTime || !validZone || duplicate || !isCurrentApiPrincipalScope(scope)) return;
    pending.current = true;
    setBusy(true);
    setMessage("");
    try {
      const saved = await apiClient.post<Schedule>("/api/automation/cron", {
        taskName: job.name, schedule: cron, timezone_id: zone.trim(),
        type: "Job", targetId: job.id, enabled: true, action: "execute",
      }, {}, scope);
      if (!mounted.current || !isCurrentApiPrincipalScope(scope)) return;
      if (!saved?.id || saved.targetId !== job.id || saved.type !== "Job") throw new Error("Unverified schedule");
      setSchedules(rows => [...(rows || []), saved]);
      setMessage("Schedule created. The next run is shown below.");
    } catch {
      if (mounted.current && isCurrentApiPrincipalScope(scope)) {
        setUncertain(true);
        setMessage("Creation could not be confirmed. Check Cron Jobs before creating another schedule.");
      }
    } finally {
      pending.current = false;
      if (mounted.current) setBusy(false);
    }
  };

  return <Dialog open onOpenChange={open => { if (!open && !busy) onClose(); }}>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>Schedule {job.name}</DialogTitle>
        <DialogDescription>Create a daily schedule for this saved job. Each run rechecks execution permissions.</DialogDescription>
      </DialogHeader>
      <div className="space-y-3">
        <div className="space-y-1"><Label htmlFor="schedule-time">Daily time</Label>
          <Input id="schedule-time" type="time" value={time} disabled={busy} onChange={e => setTime(e.target.value)} /></div>
        <div className="space-y-1"><Label htmlFor="schedule-zone">IANA timezone</Label>
          <Input id="schedule-zone" value={zone} disabled={busy} onChange={e => setZone(e.target.value)} placeholder="America/Detroit" />
          <p className="text-xs text-muted-foreground">Confirm the timezone for this recurring schedule.</p></div>
        {schedules === null && !message && <p role="status">Loading existing schedules…</p>}
        {!!existing.length && <div className="space-y-1 rounded-lg border p-3 text-sm">
          <p className="font-medium">Existing schedules</p>
          {existing.map(row => <p key={row.id}>{row.schedule} · {row.timezone_id} · {row.enabled ? "Enabled" : "Paused"} · Next {row.nextRun}</p>)}
        </div>}
        {duplicate && <p className="text-sm text-muted-foreground">A schedule already exists for this time and timezone.</p>}
        {message && <p role="status" className="text-sm">{message}</p>}
        <Button onClick={() => void save()} disabled={busy || uncertain || schedules === null || !validTime || !validZone || duplicate}>
          {busy ? "Creating…" : "Create daily schedule"}
        </Button>
      </div>
    </DialogContent>
  </Dialog>;
}
