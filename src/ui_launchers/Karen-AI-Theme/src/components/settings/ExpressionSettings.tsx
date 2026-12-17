"use client";

import { useEffect, useState, useCallback, useMemo } from 'react';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import {
  Bot,
  Loader2,
  Save,
  Sparkles,
  InfoIcon,
  Activity,
  Cloud,
  ArrowRight,
  ShieldCheck,
  Zap,
} from 'lucide-react';
import { Badge } from '../ui/badge';
import { Label } from '../ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../ui/select';
import { Button } from '../ui/button';
import { Separator } from '../ui/separator';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';
import { useToast } from '@/hooks/use-toast';
import { apiClient } from '@/lib/api';
import { cn } from '@/lib/utils';
import { normalizeModelSettingsResponse, type RuntimeSettingsResponse } from '@/lib/model-runtime-inventory';

interface ExpressionEngineConfig {
  enabled?: boolean;
  type?: string;
  metadata?: Record<string, unknown>;
  [key: string]: unknown;
}

interface ExpressionSettingsResponse {
  active_engine: string;
  fallback_order?: string[];
  can_manage_runtime?: boolean;
  engines?: Record<string, ExpressionEngineConfig>;
}

const asString = (value: unknown, fallback = ''): string => {
  return typeof value === 'string' && value.trim() ? value.trim() : fallback;
};

const getMetadataString = (value: unknown, fallback = 'auto'): string => {
  return asString(value, fallback);
};

export default function ExpressionSettings() {
  const [exprSettings, setExprSettings] = useState<ExpressionSettingsResponse | null>(null);
  const [modelSettings, setModelSettings] = useState<ReturnType<typeof normalizeModelSettingsResponse> | null>(null);
  // The backend owns deployment-wide authorization, including the verified
  // single-tenant exception. A tenant admin role alone is not sufficient.
  const canManageRuntime = exprSettings?.can_manage_runtime === true;
  const [activeEngine, setActiveEngine] = useState('');
  const [fallbackOrder, setFallbackOrder] = useState<string[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [isSaving, setIsSaving] = useState(false);
  const { toast } = useToast();

  const loadData = useCallback(async () => {
    setIsLoading(true);
    setLoadError('');
    try {
      const [exprRes, modelRes] = await Promise.all([
        apiClient.get<ExpressionSettingsResponse>('/api/settings/model/expression'),
        apiClient.get<RuntimeSettingsResponse>('/api/settings/model'),
      ]);
      const normalizedModelRes = normalizeModelSettingsResponse(modelRes);
      setExprSettings(exprRes);
      setModelSettings(normalizedModelRes);
      setActiveEngine(exprRes.active_engine);
      setFallbackOrder(exprRes.fallback_order || []);
    } catch {
      setLoadError('Karen could not load expression settings and the registered provider inventory.');
      toast({
        title: 'Initialization Error',
        description: 'Could not synchronize expression and provider systems.',
        variant: 'destructive',
      });
    } finally {
      setIsLoading(false);
    }
  }, [toast]);

  useEffect(() => { void loadData(); }, [loadData]);

  const handleSave = async (engineConfigs?: Record<string, Record<string, unknown>>, newFallbackOrder?: string[]) => {
    if (!canManageRuntime) return;
    setIsSaving(true);
    try {
      // An engine-specific edit must not implicitly change the saved primary
      // engine or fallback order. Each action writes only its own preference.
      const payload: Record<string, unknown> = engineConfigs
        ? { engine_configs: engineConfigs }
        : newFallbackOrder !== undefined
          ? { fallback_order: newFallbackOrder }
          : { active_engine: activeEngine };
      
      const response = await apiClient.put<ExpressionSettingsResponse>('/api/settings/model/expression', payload);
      setExprSettings(response);
      setActiveEngine(engineConfigs || newFallbackOrder !== undefined ? activeEngine : response.active_engine);
      if (newFallbackOrder !== undefined) setFallbackOrder(response.fallback_order || []);
      toast({ title: 'System Updated', description: 'Expression configuration saved.' });
    } catch {
      toast({
        title: 'Update Failed',
        description: 'The configuration update could not be confirmed.',
        variant: 'destructive',
      });
      await loadData();
    } finally {
      setIsSaving(false);
    }
  };

  const updateSequence = (index: number, value: string) => {
    const newOrder = [...fallbackOrder];
    if (value === 'none') {
      newOrder.splice(index, 1);
    } else {
      if (newOrder.some((id, position) => id === value && position !== index)) return;
      newOrder[index] = value;
    }
    setFallbackOrder(newOrder);
  };

  const addSequenceStep = () => {
    const next = Object.keys(exprSettings?.engines || {}).find((id) => !fallbackOrder.includes(id));
    if (!next || fallbackOrder.length >= 5) return;
    setFallbackOrder([...fallbackOrder, next]);
  };

  // Group providers by their category (use model settings data)
  const groupedProviders = useMemo(() => {
    if (!modelSettings) return { local: [], cloud: [] };
    
    // Use the library's normalization logic to ensure consistent grouping
    const normalized = modelSettings;
    
    return {
      local: normalized.localProviders || [],
      cloud: [...(normalized.thirdPartyProviders || []), ...(normalized.customProviders || [])]
    };
  }, [modelSettings]);

  const getProviderIcon = (engineId: string) => {
    if (engineId === 'local') return Activity;
    if (engineId === 'cloud') return Cloud;
    return Bot;
  };

  const getProviderLabel = (providerId: string) => {
    if (providerId === 'local') return 'Local AI (Ollama/LM Studio)';
    if (providerId === 'cloud') return 'Cloud AI (Managed APIs)';
    const p = modelSettings?.providers?.find((provider) => provider.id === providerId);
    return p?.display_name || providerId;
  };

  if (isLoading) {
    return (
      <div className="flex h-64 items-center justify-center">
        <Loader2 className="h-8 w-8 animate-spin text-primary" />
      </div>
    );
  }

  if (loadError || !exprSettings || !modelSettings) {
    return (
      <div role="alert" className="rounded-xl border border-destructive/40 bg-destructive/5 p-4 text-sm">
        <p className="font-semibold">Expression settings unavailable</p>
        <p className="mt-2 text-muted-foreground">{loadError || 'Karen did not return a complete configuration.'}</p>
        <p className="mt-2 text-muted-foreground">No engine selection or fallback policy was changed by this screen.</p>
        <Button type="button" variant="outline" className="mt-4" onClick={() => void loadData()}>Retry loading expression settings</Button>
      </div>
    );
  }

  // Only backend-described engines may expose engine-specific controls.
  const currentEngineConfig = exprSettings.engines?.[activeEngine];
  if (!currentEngineConfig) {
    return (
      <div role="alert" className="rounded-xl border border-destructive/40 p-4 text-sm">
        <p className="font-semibold">Unknown expression engine</p>
        <p className="mt-2">The selected engine is missing from Karen&apos;s registered engine inventory.</p>
        <Button type="button" variant="outline" className="mt-4" onClick={() => void loadData()}>Refresh registered engines</Button>
      </div>
    );
  }

  const preferredSubProvider = getMetadataString(currentEngineConfig.metadata?.preferred_provider);
  const preferredModel = getMetadataString(currentEngineConfig.metadata?.preferred_model);
  const selectedProvider = modelSettings.providers.find((provider) => provider.id === preferredSubProvider);
  const currentModels = selectedProvider?.models || [];
  const registeredEngines = Object.keys(exprSettings.engines || {});
  const savedFallbackUnchanged = JSON.stringify(exprSettings.fallback_order || []) === JSON.stringify(fallbackOrder);

  return (
    <div className="space-y-6">
      <Card className="border-border/40 shadow-sm transition-all hover:shadow-md">
        <CardHeader className="border-b bg-muted/20 pb-4">
          <div className="flex items-center justify-between">
            <div>
              <CardTitle className="text-xl font-bold flex items-center gap-2">
                <Sparkles className="h-5 w-5 text-primary" /> Expression Engine Management
              </CardTitle>
              {!canManageRuntime && <p role="status" className="rounded-lg border bg-muted/20 p-3 text-sm text-muted-foreground">Expression routing is shared runtime configuration. You can review it here, but only an authorized platform administrator can change the primary engine or fallback order.</p>}
              <CardDescription>Configure Karen&apos;s registered expression engines and fallback preferences. Engine activation and runtime health are verified separately.</CardDescription>
            </div>
            <TooltipProvider>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button variant="outline" size="icon" className="rounded-full">
                    <InfoIcon className="h-4 w-4" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent className="max-w-xs">
                  Select which model provider acts as the primary logical engine and define the failover sequence.
                </TooltipContent>
              </Tooltip>
            </TooltipProvider>
          </div>
        </CardHeader>
        <CardContent className="pt-6 space-y-8">
          
          {/* Main Engine Selector */}
          <div className="space-y-6">
            <div className="space-y-1">
              <Label htmlFor="engine-select" className="text-sm font-semibold uppercase tracking-wider text-muted-foreground/80">Select Engine</Label>
              <p className="text-xs text-muted-foreground">Manage engine availability and primary logical routing.</p>
            </div>

            <div className="flex flex-col gap-6">
              <div className="space-y-4">
                <Select
                  value={activeEngine}
                  disabled={isSaving}
                  onValueChange={setActiveEngine}
                >
                  <SelectTrigger id="engine-select" className="h-14 border-primary/20 bg-background/50 text-base font-bold focus:ring-primary/20 shadow-sm">
                    <SelectValue placeholder="Choose logic engine..." />
                  </SelectTrigger>
                  <SelectContent>
                    {registeredEngines.map((engineId) => (
                      <SelectItem key={engineId} value={engineId}>{getProviderLabel(engineId)}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>

                {/* Configuration Card for Selected Engine */}
                <div className={cn(
                  "rounded-2xl border p-6 transition-all duration-300",
                  currentEngineConfig.enabled ? "border-primary/30 bg-primary/[0.02] shadow-sm" : "border-border/40 bg-muted/10 opacity-70"
                )}>
                  <div className="flex flex-col gap-8">
                    {/* Header Row */}
                    <div className="flex flex-col gap-6 sm:flex-row sm:items-center sm:justify-between border-b border-border/40 pb-6">
                      <div className="flex items-start gap-4">
                        <div className="flex h-12 w-12 items-center justify-center rounded-2xl border border-primary/30 bg-background text-primary shadow-sm">
                          {(() => {
                             const Icon = getProviderIcon(activeEngine);
                             return <Icon className={cn("h-6 w-6", currentEngineConfig.enabled && "animate-pulse")} />;
                          })()}
                        </div>
                        <div className="space-y-1">
                          <div className="flex items-center gap-2">
                            <h4 className="text-sm font-bold uppercase tracking-tight">{getProviderLabel(activeEngine)}</h4>
                            {exprSettings?.active_engine === activeEngine && (
                              <Badge className="h-5 text-[8px] bg-primary text-primary-foreground border-none uppercase tracking-widest px-2">Saved primary</Badge>
                            )}
                            <Badge variant={currentEngineConfig.enabled ? "outline" : "secondary"} className={cn("h-5 text-[8px] uppercase px-1.5 font-bold", currentEngineConfig.enabled ? "text-emerald-500 border-emerald-500/30" : "")}>
                              {currentEngineConfig.enabled ? "Enabled" : "Disabled"}
                            </Badge>
                          </div>
                          <p className="text-xs text-muted-foreground">Select specific models and runtimes for this logic layer.</p>
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-3">
                        <Button 
                          variant={exprSettings?.active_engine === activeEngine ? "secondary" : "default"}
                          size="sm"
                          className="h-9 text-[10px] font-bold uppercase tracking-widest shadow-sm min-w-[120px]"
                          onClick={() => handleSave()}
                          disabled={!canManageRuntime || isSaving || exprSettings?.active_engine === activeEngine || !currentEngineConfig.enabled}
                        >
                          {exprSettings?.active_engine === activeEngine ? <ShieldCheck className="h-4 w-4 mr-2" /> : <Zap className="h-4 w-4 mr-2" />}
                          {exprSettings?.active_engine === activeEngine ? "Saved primary" : "Set as Primary"}
                        </Button>
                        
                        <div className="flex items-center bg-background/50 rounded-xl border border-border/60 p-1 shadow-inner gap-1">
                          <Button 
                            variant="ghost" 
                            size="sm" 
                            className={cn("h-7 px-3 text-[9px] font-bold uppercase tracking-widest rounded-lg", currentEngineConfig.enabled ? "text-amber-600 hover:bg-amber-50" : "text-emerald-600 hover:bg-emerald-50")}
                            onClick={() => handleSave({ [activeEngine]: { enabled: !currentEngineConfig.enabled } })}
                            disabled={!canManageRuntime || isSaving}
                          >
                            {currentEngineConfig.enabled ? "Disable" : "Enable"}
                          </Button>
                        </div>
                      </div>
                    </div>

                    {/* Options Row */}
                    <div className="grid gap-6 md:grid-cols-2">
                       {/* Sub-Provider Selection (Contextual) */}
                       {(activeEngine === 'local' || activeEngine === 'cloud') && (
                         <div className="space-y-3">
                           <Label className="text-[10px] font-bold uppercase tracking-widest text-primary">Preferred Provider</Label>
                           <Select
                             value={preferredSubProvider}
                             disabled={!canManageRuntime || isSaving}
                             onValueChange={(val) => handleSave({ [activeEngine]: { metadata: { preferred_provider: val, preferred_model: 'auto' } } })}
                           >
                             <SelectTrigger className="h-11 bg-background border-border/60 font-semibold text-xs">
                               <SelectValue placeholder="Select provider..." />
                             </SelectTrigger>
                             <SelectContent>
                               <SelectItem value="auto">Automatic (Runtime Default)</SelectItem>
                               {(activeEngine === 'local' ? groupedProviders.local : groupedProviders.cloud).map((provider) => (
                                 <SelectItem key={provider.id} value={provider.id}>{provider.display_name}</SelectItem>
                               ))}
                             </SelectContent>
                           </Select>
                           <p className="text-[10px] text-muted-foreground">Pick a specific provider for this engine slot.</p>
                         </div>
                       )}

                       {/* Model Selection */}
                       <div className="space-y-3">
                          <div className="flex items-center justify-between">
                            <Label className="text-[10px] font-bold uppercase tracking-widest text-primary">Target Model</Label>
                            <Badge variant="secondary" className="h-4 text-[7px] font-mono opacity-60">ID: {preferredModel}</Badge>
                          </div>
                          <Select
                            value={preferredModel}
                            disabled={!canManageRuntime || isSaving || !selectedProvider}
                            onValueChange={(val) => handleSave({ [activeEngine]: { metadata: { preferred_provider: preferredSubProvider, preferred_model: val } } })}
                          >
                            <SelectTrigger className="h-11 bg-background border-border/60 font-semibold text-xs">
                              <SelectValue placeholder="Choose a model..." />
                            </SelectTrigger>
                            <SelectContent className="max-h-[300px]">
                              <SelectItem value="auto">Automatic Selection</SelectItem>
                              {currentModels.map((model) => (
                                <SelectItem key={model.id} value={model.id} className="text-[10px]">
                                   <div className="flex flex-col">
                                      <span className="font-bold">{model.name}</span>
                                      <span className="text-[9px] opacity-60 uppercase">{model.family} • {model.id}</span>
                                   </div>
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                          <p className="text-[10px] text-muted-foreground">Choose a provider first. This is a configured preference, not proof of model readiness.</p>
                       </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <Separator className="bg-border/30" />

          {/* Automatic Fallback Sequence */}
          <div className="space-y-6">
            <div className="flex items-center justify-between">
              <div className="space-y-1">
                <Label className="text-sm font-semibold uppercase tracking-wider text-muted-foreground/80">Automatic Fallback Sequence</Label>
                <p className="text-xs text-muted-foreground">Configured fallback candidates. Runtime policy, eligibility and budget still apply.</p>
              </div>
              <div className="flex gap-2">
                <Button 
                  variant="outline"
                  size="sm"
                  className="h-8 text-[10px] font-bold uppercase tracking-widest border-primary/20 hover:bg-primary/5"
                  onClick={addSequenceStep}
                  disabled={!canManageRuntime || isSaving || fallbackOrder.length >= 5 || registeredEngines.every((id) => fallbackOrder.includes(id))}
                >
                  Add Step
                </Button>
                <Button
                  variant="default"
                  size="sm"
                  className="h-8 text-[10px] font-bold uppercase tracking-widest shadow-md"
                  onClick={() => handleSave(undefined, fallbackOrder)}
                  disabled={!canManageRuntime || isSaving || savedFallbackUnchanged}
                >
                  {isSaving ? <Loader2 className="h-3 w-3 animate-spin mr-2" /> : <Save className="h-3 w-3 mr-2" />}
                  Save Expression
                </Button>

              </div>
            </div>

            <div className="space-y-3 max-w-2xl">
              {fallbackOrder.map((id, index) => {
                const isEnabled = exprSettings?.engines?.[id]?.enabled === true;
                const Icon = getProviderIcon(id);
                
                return (
                  <div key={`${id}-${index}`} className="flex items-center gap-3">
                    <div className="flex h-9 w-9 items-center justify-center rounded-full bg-primary/10 text-primary border border-primary/20 text-xs font-mono font-bold shrink-0">
                      {index + 1}
                    </div>
                    
                    <div className={cn(
                      "flex-1 flex items-center justify-between rounded-xl border p-2 pl-4 transition-all",
                      isEnabled ? "bg-background border-border/60 shadow-sm" : "bg-muted/10 border-border/40 opacity-50 grayscale"
                    )}>
                      <div className="flex items-center gap-3 flex-1">
                        <Icon className="h-4 w-4 text-primary/60" />
                        <Select
                          value={id}
                          disabled={!canManageRuntime || isSaving}
                          onValueChange={(val) => updateSequence(index, val)}
                        >
                          <SelectTrigger className="h-9 border-none bg-transparent font-bold uppercase tracking-tight text-xs p-0 focus:ring-0">
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                             {registeredEngines.filter((engineId) => engineId === id || !fallbackOrder.includes(engineId)).map((engineId) => (
                               <SelectItem key={engineId} value={engineId}>{getProviderLabel(engineId)}</SelectItem>
                             ))}
                             <SelectItem value="none" className="text-destructive text-[10px] font-bold uppercase tracking-widest border-t">Remove Step</SelectItem>
                          </SelectContent>
                        </Select>
                      </div>
                      
                      {/* Show overrides if present */}
                      <div className="flex items-center gap-2 mr-3">
                         {asString(exprSettings?.engines?.[id]?.metadata?.preferred_model) && (
                            <Badge variant="outline" className="h-5 text-[7px] border-primary/20 bg-primary/5 text-primary">
                               MODEL: {asString(exprSettings?.engines?.[id]?.metadata?.preferred_model)}
                            </Badge>
                         )}
                         <Badge variant="secondary" className="h-5 text-[8px] bg-muted/40 font-mono text-muted-foreground shrink-0">
                           SLOT {index + 1}
                         </Badge>
                      </div>
                    </div>
                    
                    {index < fallbackOrder.length - 1 && (
                       <ArrowRight className="h-4 w-4 text-muted-foreground/30 shrink-0" />
                    )}
                  </div>
                );
              })}
              
              {fallbackOrder.length === 0 && (
                <p className="text-sm text-muted-foreground">No additional fallback configured.</p>
              )}

            </div>
            
            <div className="rounded-xl border bg-muted/5 p-4 max-w-2xl">
              <p className="text-[10px] text-muted-foreground leading-relaxed italic">
                <InfoIcon className="h-3 w-3 inline mr-1 mb-0.5" />
                These are saved routing preferences, not a guarantee of runtime availability. If all eligible attempts fail, Karen reports the failure.
              </p>
            </div>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
