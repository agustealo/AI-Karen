"use client";

import { useCallback, useEffect, useState } from "react";
import { AlertCircle, Gauge, Loader2, RefreshCw, Save } from "lucide-react";

import { apiClient } from "@/lib/api";
import { useToast } from "@/hooks/use-toast";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";

type PerformanceConfiguration = {
  enable_performance_optimization: boolean;
  deployment_mode: string;
  enable_lazy_loading: boolean;
  enable_gpu_offloading: boolean;
  enable_service_consolidation: boolean;
  enable_gpu_memory_optimization: boolean;
  enable_performance_monitoring: boolean;
  enable_performance_alerts: boolean;
  cpu_threshold: number;
  memory_threshold: number;
  response_time_threshold: number;
  max_worker_threads: number;
  cache_size_mb: number;
};

type PerformanceOptimizationConfigResponse = {
  configuration?: Partial<PerformanceConfiguration>;
  deployment_profile?: string;
  validation_status?: { valid?: boolean; errors?: string[]; warnings?: string[] } | boolean;
};

type PerformanceOptimizationStatusResponse = {
  optimization_enabled?: boolean;
  deployment_mode?: string;
  components?: Record<string, boolean>;
  error?: string;
};

const DEFAULT_CONFIG: PerformanceConfiguration = {
  enable_performance_optimization: true,
  deployment_mode: "development",
  enable_lazy_loading: true,
  enable_gpu_offloading: false,
  enable_service_consolidation: false,
  enable_gpu_memory_optimization: false,
  enable_performance_monitoring: true,
  enable_performance_alerts: true,
  cpu_threshold: 80,
  memory_threshold: 85,
  response_time_threshold: 2,
  max_worker_threads: 4,
  cache_size_mb: 256,
};

function mergeConfiguration(
  raw?: Partial<PerformanceConfiguration> | null,
): PerformanceConfiguration {
  if (!raw || typeof raw !== "object") {
    return { ...DEFAULT_CONFIG };
  }
  return {
    enable_performance_optimization:
      typeof raw.enable_performance_optimization === "boolean"
        ? raw.enable_performance_optimization
        : DEFAULT_CONFIG.enable_performance_optimization,
    deployment_mode:
      typeof raw.deployment_mode === "string" && raw.deployment_mode.length > 0
        ? raw.deployment_mode
        : DEFAULT_CONFIG.deployment_mode,
    enable_lazy_loading:
      typeof raw.enable_lazy_loading === "boolean"
        ? raw.enable_lazy_loading
        : DEFAULT_CONFIG.enable_lazy_loading,
    enable_gpu_offloading:
      typeof raw.enable_gpu_offloading === "boolean"
        ? raw.enable_gpu_offloading
        : DEFAULT_CONFIG.enable_gpu_offloading,
    enable_service_consolidation:
      typeof raw.enable_service_consolidation === "boolean"
        ? raw.enable_service_consolidation
        : DEFAULT_CONFIG.enable_service_consolidation,
    enable_gpu_memory_optimization:
      typeof raw.enable_gpu_memory_optimization === "boolean"
        ? raw.enable_gpu_memory_optimization
        : DEFAULT_CONFIG.enable_gpu_memory_optimization,
    enable_performance_monitoring:
      typeof raw.enable_performance_monitoring === "boolean"
        ? raw.enable_performance_monitoring
        : DEFAULT_CONFIG.enable_performance_monitoring,
    enable_performance_alerts:
      typeof raw.enable_performance_alerts === "boolean"
        ? raw.enable_performance_alerts
        : DEFAULT_CONFIG.enable_performance_alerts,
    cpu_threshold:
      typeof raw.cpu_threshold === "number" && Number.isFinite(raw.cpu_threshold)
        ? raw.cpu_threshold
        : DEFAULT_CONFIG.cpu_threshold,
    memory_threshold:
      typeof raw.memory_threshold === "number" && Number.isFinite(raw.memory_threshold)
        ? raw.memory_threshold
        : DEFAULT_CONFIG.memory_threshold,
    response_time_threshold:
      typeof raw.response_time_threshold === "number" && Number.isFinite(raw.response_time_threshold)
        ? raw.response_time_threshold
        : DEFAULT_CONFIG.response_time_threshold,
    max_worker_threads:
      typeof raw.max_worker_threads === "number" && Number.isFinite(raw.max_worker_threads)
        ? raw.max_worker_threads
        : DEFAULT_CONFIG.max_worker_threads,
    cache_size_mb:
      typeof raw.cache_size_mb === "number" && Number.isFinite(raw.cache_size_mb)
        ? raw.cache_size_mb
        : DEFAULT_CONFIG.cache_size_mb,
  };
}

export default function OptimizationSettings() {
  const { toast } = useToast();
  const [form, setForm] = useState<PerformanceConfiguration>(DEFAULT_CONFIG);
  const [status, setStatus] = useState<PerformanceOptimizationStatusResponse | null>(null);
  const [validationWarnings, setValidationWarnings] = useState<string[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const loadSettings = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const [configResult, statusResult] = await Promise.allSettled([
        apiClient.get<PerformanceOptimizationConfigResponse>("/api/performance/optimization/config"),
        apiClient.get<PerformanceOptimizationStatusResponse>("/api/performance/optimization/status"),
      ]);

      const errors: string[] = [];
      if (configResult.status === "fulfilled") {
        setForm(mergeConfiguration(configResult.value.configuration));
        const vs = configResult.value.validation_status;
        if (vs && typeof vs === "object" && Array.isArray(vs.warnings)) {
          setValidationWarnings(vs.warnings);
        } else {
          setValidationWarnings([]);
        }
      } else {
        errors.push(
          configResult.reason instanceof Error
            ? configResult.reason.message
            : "Could not load performance optimization configuration.",
        );
      }

      if (statusResult.status === "fulfilled") {
        setStatus(statusResult.value);
      } else {
        setStatus(null);
        errors.push(
          statusResult.reason instanceof Error
            ? statusResult.reason.message
            : "Could not load performance optimization status.",
        );
      }

      if (errors.length > 0) {
        setLoadError(errors.join(" "));
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadSettings();
  }, [loadSettings]);

  const handleSave = async () => {
    setSaving(true);
    try {
      const response = await apiClient.post<{
        success?: boolean;
        updated_config?: Partial<PerformanceConfiguration>;
      }>("/api/performance/optimization/config", form);
      if (response.updated_config) {
        setForm(mergeConfiguration(response.updated_config));
      }
      toast({
        title: "Performance settings updated",
        description: "Validated performance configuration was published to the runtime.",
      });
      await loadSettings();
    } catch (error) {
      toast({
        title: "Save failed",
        description:
          error instanceof Error
            ? error.message
            : "Karen could not validate or update performance settings.",
        variant: "destructive",
      });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h3 className="text-lg font-semibold tracking-tight">Runtime Performance</h3>
          <p className="text-sm text-muted-foreground">
            Manage canonical performance thresholds and runtime monitoring settings.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={() => void loadSettings()} disabled={loading}>
          <RefreshCw className={`mr-2 h-4 w-4 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </Button>
      </div>

      {loadError && (
        <Alert variant="destructive">
          <AlertCircle className="h-4 w-4" />
          <AlertTitle>Performance settings unavailable</AlertTitle>
          <AlertDescription>{loadError}</AlertDescription>
        </Alert>
      )}

      {validationWarnings.length > 0 && (
        <Alert>
          <AlertCircle className="h-4 w-4" />
          <AlertTitle>Configuration notices</AlertTitle>
          <AlertDescription>{validationWarnings.join(" ")}</AlertDescription>
        </Alert>
      )}

      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle className="text-base">Performance Configuration</CardTitle>
            <CardDescription>
              Saved directly to the canonical backend performance configuration contract.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-5">
            <div className="flex items-center justify-between gap-4">
              <div>
                <Label htmlFor="perf-opt-enabled">Enable performance optimization</Label>
                <p className="text-xs text-muted-foreground">
                  Controls runtime optimization and threshold tracking.
                </p>
              </div>
              <Switch
                id="perf-opt-enabled"
                checked={form.enable_performance_optimization}
                onCheckedChange={(checked) =>
                  setForm((prev) => ({ ...prev, enable_performance_optimization: checked }))
                }
                disabled={loading || saving}
              />
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label htmlFor="perf-deployment-mode">Deployment mode</Label>
                <Select
                  value={form.deployment_mode}
                  onValueChange={(value) => setForm((prev) => ({ ...prev, deployment_mode: value }))}
                  disabled={loading || saving}
                >
                  <SelectTrigger id="perf-deployment-mode">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="development">Development</SelectItem>
                    <SelectItem value="production">Production</SelectItem>
                    <SelectItem value="high_performance">High performance</SelectItem>
                    <SelectItem value="memory_constrained">Memory constrained</SelectItem>
                  </SelectContent>
                </Select>
              </div>

              <div className="space-y-2">
                <Label htmlFor="perf-worker-threads">Max worker threads</Label>
                <Input
                  id="perf-worker-threads"
                  type="number"
                  min={1}
                  max={64}
                  value={form.max_worker_threads}
                  onChange={(e) =>
                    setForm((prev) => ({
                      ...prev,
                      max_worker_threads: Number(e.target.value) || 1,
                    }))
                  }
                  disabled={loading || saving}
                />
              </div>

              <div className="space-y-2">
                <Label htmlFor="perf-cpu-threshold">CPU threshold (%)</Label>
                <Input
                  id="perf-cpu-threshold"
                  type="number"
                  min={1}
                  max={100}
                  value={form.cpu_threshold}
                  onChange={(e) =>
                    setForm((prev) => ({
                      ...prev,
                      cpu_threshold: Number(e.target.value) || 80,
                    }))
                  }
                  disabled={loading || saving}
                />
              </div>

              <div className="space-y-2">
                <Label htmlFor="perf-memory-threshold">Memory threshold (%)</Label>
                <Input
                  id="perf-memory-threshold"
                  type="number"
                  min={1}
                  max={100}
                  value={form.memory_threshold}
                  onChange={(e) =>
                    setForm((prev) => ({
                      ...prev,
                      memory_threshold: Number(e.target.value) || 85,
                    }))
                  }
                  disabled={loading || saving}
                />
              </div>
            </div>

            <div className="flex items-center justify-between gap-4">
              <div>
                <Label htmlFor="perf-monitoring-enabled">Performance monitoring</Label>
                <p className="text-xs text-muted-foreground">
                  Collect canonical API and runtime performance metrics.
                </p>
              </div>
              <Switch
                id="perf-monitoring-enabled"
                checked={form.enable_performance_monitoring}
                onCheckedChange={(checked) =>
                  setForm((prev) => ({ ...prev, enable_performance_monitoring: checked }))
                }
                disabled={loading || saving}
              />
            </div>

            <div className="flex justify-end">
              <Button onClick={() => void handleSave()} disabled={loading || saving}>
                {saving ? (
                  <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                ) : (
                  <Save className="mr-2 h-4 w-4" />
                )}
                Save settings
              </Button>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <Gauge className="h-4 w-4" />
              Runtime Status
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-sm">
            <div className="flex items-center justify-between gap-4">
              <span className="text-muted-foreground">Optimization</span>
              <Badge variant={status?.optimization_enabled ? "default" : "secondary"}>
                {status?.optimization_enabled ? "Enabled" : "Disabled"}
              </Badge>
            </div>
            <div className="flex items-center justify-between gap-4">
              <span className="text-muted-foreground">Mode</span>
              <span className="font-medium">{status?.deployment_mode ?? "unknown"}</span>
            </div>
            {status?.components &&
              Object.entries(status.components).map(([name, available]) => (
                <div key={name} className="flex items-center justify-between gap-4">
                  <span className="text-muted-foreground">{name}</span>
                  <span className="font-medium">{available ? "Available" : "Unavailable"}</span>
                </div>
              ))}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
