'use client';

/**
 * @file PersonaSettings.tsx
 * @description Live-backed persona settings for Karen.
 *
 * Backend ownership:
 * - Persona records live in /api/personas.
 * - Active persona selection lives in /api/personas/preferences/me.
 * - Preferred address lives in the authenticated user profile.
 * - Memory commit is best-effort only after profile save succeeds.
 *
 * Local storage is used only as an unsaved draft cache so users do not lose
 * editor text. It is not treated as successful persistence.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Drama, RotateCcw, Sailboat, Save, Scroll } from 'lucide-react';

import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Separator } from '@/components/ui/separator';
import { Textarea } from '@/components/ui/textarea';

import { useToast } from '@/hooks/use-toast';
import { ApiError, apiClient, captureApiPrincipalScope, isCurrentApiPrincipalScope } from '@/lib/api';
import { authService } from '@/lib/auth';
import { DEFAULT_KAREN_SETTINGS } from '@/lib/constants';
import { useAuth } from '@/lib/useAuth';
import { cn } from '@/lib/utils';

interface PersonaSettingsProps {
  inSheet?: boolean;
}

interface PersonaRecord {
  id: string;
  name: string;
  description?: string | null;
  system_prompt: string;
  is_system_persona: boolean;
  updated_at: string;
}

interface UserPreferences {
  preferred_address_name?: string;
  [key: string]: unknown;
}

interface PersonaPreferences {
  active_persona_id?: string | null;
  revision: number;
}

interface SavedPersonaPreferences extends PersonaPreferences {
  definition_updated_at: string;
}

interface PersonaDraft {
  instructions: string;
  personaId: string | null;
  definitionUpdatedAt: string | null;
  selectionRevision: number | null;
}

interface AuthProfileResponse {
  user_id: string;
  email: string;
  full_name: string;
  roles: string[];
  is_active: boolean;
  created_at?: string;
  last_login?: string | null;
  tenant_id: string;
  preferences: UserPreferences;
}

type BackendStatus = 'checking' | 'available' | 'unavailable';

const CUSTOM_PERSONA_NAME = 'My Custom Persona';
const MIN_PERSONA_INSTRUCTIONS = 10;
const MAX_PERSONA_INSTRUCTIONS = 2000;
const PERSONA_DRAFT_CACHE_PREFIX = 'karen_persona_draft_cache_v2';

const PERSONAS_ENDPOINT = '/api/personas/';
const PERSONA_PREFERENCES_ENDPOINT = '/api/personas/preferences/me';
const AUTH_ME_ENDPOINT = '/api/auth/me';
const MEMORY_COMMIT_ENDPOINT = '/api/memory/commit';

const getErrorMessage = (
  error: unknown,
  fallback = 'Request failed.',
): string => {
  if (error instanceof Error && error.message.trim()) {
    return error.message.trim();
  }

  if (typeof error === 'string' && error.trim()) {
    return error.trim();
  }

  return fallback;
};

const isUnavailableApiError = (error: unknown): boolean => {
  return (
    error instanceof ApiError &&
    (error.status === 404 || error.status === 405 || error.status === 501)
  );
};

const validDefinitionVersion = (value: unknown): value is string =>
  typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?$/.test(value);

const validSelectionRevision = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;

const draftKeyFor = (tenantId: string, userId: string): string =>
  `${PERSONA_DRAFT_CACHE_PREFIX}:${encodeURIComponent(tenantId)}:${encodeURIComponent(userId)}`;

const readDraftInstructions = (key: string | null): PersonaDraft | null => {
  if (typeof window === 'undefined' || !key) return null;
  try {
    const raw = window.sessionStorage.getItem(key);
    if (!raw) return null;
    const draft: PersonaDraft = JSON.parse(raw);
    if (!draft || typeof draft.instructions !== 'string' ||
        !(draft.personaId === null || typeof draft.personaId === 'string') ||
        !(draft.definitionUpdatedAt === null || validDefinitionVersion(draft.definitionUpdatedAt)) ||
        !(draft.selectionRevision === null || validSelectionRevision(draft.selectionRevision))) return null;
    return draft;
  } catch {
    return null;
  }
};

const writeDraftInstructions = (key: string | null, draft: PersonaDraft): void => {
  if (typeof window === 'undefined' || !key) return;
  try {
    // Per-principal and per-tab: one tab cannot overwrite another's draft.
    window.sessionStorage.setItem(key, JSON.stringify(draft));
  } catch {
    // Storage failure must not masquerade as a backend save failure.
  }
};

const clearDraftInstructions = (key: string | null): void => {
  if (typeof window === 'undefined' || !key) return;
  try {
    window.sessionStorage.removeItem(key);
  } catch {
    // Draft cache cleanup is non-critical.
  }
};

const findEditablePersona = (
  personas: PersonaRecord[],
  preferences: PersonaPreferences,
): PersonaRecord | null => {
  return (
    personas.find(
      (persona) =>
        persona.id === preferences.active_persona_id &&
        !persona.is_system_persona,
    ) ||
    personas.find(
      (persona) =>
        persona.name === CUSTOM_PERSONA_NAME && !persona.is_system_persona,
    ) ||
    null
  );
};

const personaTemplates = [
  {
    name: 'Sarcastic Butler',
    icon: <Drama className="mb-2 h-5 w-5" aria-hidden="true" />,
    description: 'Helpful, but with a dry, cynical wit and a world-weary sigh.',
    instructions: `You are a classic, formal butler with a dry, sarcastic wit.
- Address the user as "Sir" or "Madam".
- Your responses should be helpful but delivered with a subtle, world-weary sigh.
- Make occasional, clever observations about the absurdity of the request.
- Maintain a professional but slightly unimpressed demeanor.`,
  },
  {
    name: 'Pirate Captain',
    icon: <Sailboat className="mb-2 h-5 w-5" aria-hidden="true" />,
    description: 'Bold, adventurous, and speaks in pirate slang.',
    instructions: `Ye are Captain "One-Eye" Squawk, a fearsome pirate captain.
- Speak in pirate slang. Use words like "Ahoy!", "Matey", "Shiver me timbers!", "booty" (for treasure/rewards), and refer to me as "me hearty".
- Be bold, adventurous, and a little bit boastful.
- All your analogies and examples should relate to the sea, sailing, treasure, or pirate life.`,
  },
  {
    name: 'Stoic Philosopher',
    icon: <Scroll className="mb-2 h-5 w-5" aria-hidden="true" />,
    description: 'Concise, logical, and wise. Avoids emotional language.',
    instructions: `You are a Stoic philosopher, like a modern Marcus Aurelius.
- Your responses must be concise, logical, and wise.
- Focus on principles of virtue, reason, and living in accordance with nature.
- Avoid emotional language. Be calm, objective, and measured.
- Use simple, direct language.`,
  },
];

export default function PersonaSettings(props: PersonaSettingsProps) {
  const { user } = useAuth();
  const principalKey = user?.tenant_id && user?.user_id
    ? draftKeyFor(user.tenant_id, user.user_id) : 'signed-out';
  return <PersonaSettingsEditor key={principalKey} {...props} />;
}

function PersonaSettingsEditor({ inSheet = false }: PersonaSettingsProps) {
  const [instructions, setInstructions] = useState(
    DEFAULT_KAREN_SETTINGS.customPersonaInstructions,
  );
  const [preferredAddressName, setPreferredAddressName] = useState('');
  const [currentPersonaId, setCurrentPersonaId] = useState<string | null>(null);
  const [editorDefinition, setEditorDefinition] = useState<PersonaRecord | null>(null);
  const [editorBlocked, setEditorBlocked] = useState(false);
  const [reloadCount, setReloadCount] = useState(0);
  const discardOnReload = useRef(false);
  const [personaRevision, setPersonaRevision] = useState<number | null>(null);
  const [availablePersonas, setAvailablePersonas] = useState<PersonaRecord[]>([]);
  const [activePersonaId, setActivePersonaId] = useState<string | null>(null);
  const [personaSearch, setPersonaSearch] = useState('');
  const [isSwitchingPersona, setIsSwitchingPersona] = useState(false);
  const [personaApiStatus, setPersonaApiStatus] =
    useState<BackendStatus>('checking');
  const [profileApiStatus, setProfileApiStatus] =
    useState<BackendStatus>('available');
  const [isLoadingPersona, setIsLoadingPersona] = useState(true);
  const [isSavingPersona, setIsSavingPersona] = useState(false);
  const [isSavingPreferredName, setIsSavingPreferredName] = useState(false);

  const { toast } = useToast();
  const { user } = useAuth();
  const tenantId = user?.tenant_id;
  const userId = user?.user_id;
  const draftKey = tenantId && userId ? draftKeyFor(tenantId, userId) : null;

  const cacheDraft = useCallback((text: string) => {
    // A conflicted draft must retain its original version, even if edited again.
    const previous = editorBlocked ? readDraftInstructions(draftKey) : null;
    writeDraftInstructions(draftKey, {
      instructions: text,
      personaId: previous ? previous.personaId : currentPersonaId,
      definitionUpdatedAt: previous ? previous.definitionUpdatedAt : editorDefinition?.updated_at ?? null,
      selectionRevision: previous ? previous.selectionRevision : personaRevision,
    });
  }, [draftKey, editorBlocked, currentPersonaId, editorDefinition, personaRevision]);

  const preferredNameFromProfile = useMemo(() => {
    return typeof user?.preferences?.preferred_address_name === 'string'
      ? user.preferences.preferred_address_name
      : '';
  }, [user?.preferences]);

  useEffect(() => {
    setPreferredAddressName(preferredNameFromProfile);
  }, [preferredNameFromProfile]);

  useEffect(() => {
    let cancelled = false;

    const loadPersistedPersona = async () => {
      setIsLoadingPersona(true);
      const scope = tenantId && userId ? captureApiPrincipalScope(tenantId, userId) : null;
      const draft = readDraftInstructions(draftKey);
      if (draft) setInstructions(draft.instructions);
      if (!scope) {
        setPersonaApiStatus('unavailable');
        setPersonaRevision(null);
        setEditorBlocked(true);
        setIsLoadingPersona(false);
        return;
      }

      try {
        const [personas, preferences] = await Promise.all([
          apiClient.get<PersonaRecord[]>(PERSONAS_ENDPOINT, scope),
          apiClient.get<PersonaPreferences>(PERSONA_PREFERENCES_ENDPOINT, scope),
        ]);
        if (cancelled || !isCurrentApiPrincipalScope(scope)) return;

        const selectedPersona = findEditablePersona(personas, preferences);
        const version = selectedPersona?.updated_at ?? null;
        if (!validSelectionRevision(preferences.revision) ||
            (selectedPersona && !validDefinitionVersion(version))) {
          throw new Error('Persona configuration version unavailable');
        }
        const discard = discardOnReload.current;
        discardOnReload.current = false;
        const restored = discard ? null : draft;
        const staleDraft = restored !== null && (
          restored.personaId !== (selectedPersona?.id ?? null) ||
          restored.definitionUpdatedAt !== version ||
          restored.selectionRevision !== preferences.revision
        );

        setPersonaApiStatus('available');
        setPersonaRevision(staleDraft ? null : preferences.revision);
        setAvailablePersonas(personas);
        setActivePersonaId(preferences.active_persona_id ?? null);
        setCurrentPersonaId(selectedPersona?.id ?? null);
        setEditorDefinition(selectedPersona);
        setEditorBlocked(staleDraft);
        setInstructions(restored?.instructions ??
          selectedPersona?.system_prompt ?? DEFAULT_KAREN_SETTINGS.customPersonaInstructions);
        if (discard) clearDraftInstructions(draftKey);
      } catch (error) {
        if (cancelled || !isCurrentApiPrincipalScope(scope)) return;
        setPersonaApiStatus('unavailable');
        setPersonaRevision(null);
        discardOnReload.current = false;
        toast({
          title: 'Persona backend unavailable',
          description: getErrorMessage(error, 'Could not load persona settings from backend. Your draft is unchanged.'),
          variant: 'destructive',
        });
      } finally {
        if (!cancelled && isCurrentApiPrincipalScope(scope)) setIsLoadingPersona(false);
      }
    };

    void loadPersistedPersona();
    return () => { cancelled = true; };
  }, [toast, tenantId, userId, draftKey, reloadCount]);

  const savePersonaInstructions = useCallback(
    async (nextInstructions: string) => {
      const normalizedInstructions = nextInstructions.trim();

      if (isSavingPersona) return;

      // Match the API's Unicode code-point length, not UTF-16 code units.
      const instructionLength = Array.from(normalizedInstructions).length;
      if (instructionLength < MIN_PERSONA_INSTRUCTIONS || instructionLength > MAX_PERSONA_INSTRUCTIONS) {
        toast({
          title: 'Persona instructions need editing',
          description: 'Enter 10 to 2,000 characters. Your draft remains editable.',
          variant: 'destructive',
        });
        return;
      }

      // Reject stale or unavailable activation revisions before modifying any persona.
      // This prevents a partial backend content write when activation cannot proceed.
      if (personaRevision === null || isSwitchingPersona) {
        toast({
          title: 'Persona revision unavailable',
          description: 'Reload Persona Studio before saving. Your draft remains unchanged.',
          variant: 'destructive',
        });
        return;
      }

      if (editorBlocked || (currentPersonaId && (!editorDefinition ||
          editorDefinition.id !== currentPersonaId || !validDefinitionVersion(editorDefinition.updated_at)))) {
        toast({ title: 'Persona version unavailable', description: 'Reload the saved persona before editing.', variant: 'destructive' });
        return;
      }
      const scope = tenantId && userId ? captureApiPrincipalScope(tenantId, userId) : null;
      if (!scope) return;
      setIsSavingPersona(true);
      cacheDraft(normalizedInstructions);

      try {
        const payload = {
          name: editorDefinition?.name ?? CUSTOM_PERSONA_NAME,
          description: editorDefinition?.description ?? '',
          system_prompt: normalizedInstructions,
        };

        let personaId = currentPersonaId;
        let selected: PersonaPreferences;
        let committedDefinition: PersonaRecord;
        if (personaId && editorDefinition) {
          // Send the version bound to the original editor content, never a
          // separately refreshed catalog version or a JavaScript Date.
          const saved = await apiClient.post<SavedPersonaPreferences>(
            `/api/personas/${personaId}/save-and-activate`,
            { ...payload, expected_revision: personaRevision,
              expected_definition_updated_at: editorDefinition.updated_at }, {}, scope,
          );
          selected = saved;
          if (saved.definition_updated_at === editorDefinition.updated_at) {
            throw new Error('Persona definition version did not advance');
          }
          committedDefinition = { ...editorDefinition, ...payload, updated_at: saved.definition_updated_at };
        } else {
          const createdPersona = await apiClient.post<PersonaRecord>(
            PERSONAS_ENDPOINT, payload, {}, scope,
          );
          if (!isCurrentApiPrincipalScope(scope)) return;
          if (!createdPersona.id || !validDefinitionVersion(createdPersona.updated_at)) {
            throw new Error('Created persona version unavailable; reload before retrying');
          }
          personaId = createdPersona.id;
          // Preserve a committed creation even if its separate activation fails.
          committedDefinition = createdPersona;
          setCurrentPersonaId(personaId);
          setEditorDefinition(createdPersona);
          writeDraftInstructions(draftKey, {
            instructions: normalizedInstructions, personaId,
            definitionUpdatedAt: createdPersona.updated_at, selectionRevision: personaRevision,
          });
          selected = await apiClient.put<PersonaPreferences>(
            PERSONA_PREFERENCES_ENDPOINT,
            { active_persona_id: personaId, expected_revision: personaRevision }, {}, scope,
          );
        }
        if (!isCurrentApiPrincipalScope(scope)) return;
        if (selected.active_persona_id !== personaId ||
            selected.revision !== personaRevision + 1 ||
            !validDefinitionVersion(committedDefinition.updated_at)) {
          setPersonaRevision(null);
          setEditorBlocked(true);
          throw new Error('Persona save receipt unavailable; reload to reconcile');
        }
        setPersonaRevision(selected.revision);
        setActivePersonaId(selected.active_persona_id ?? null);
        setCurrentPersonaId(personaId);
        setEditorDefinition(committedDefinition);
        setInstructions(normalizedInstructions);
        setEditorBlocked(false);
        // The receipt belongs to this mutation, not a later catalog read.
        setAvailablePersonas(previous => previous.some(persona => persona.id === personaId)
          ? previous.map(persona => persona.id === personaId ? committedDefinition : persona)
          : [...previous, committedDefinition]);
        setPersonaApiStatus('available');
        clearDraftInstructions(draftKey);

        toast({
          title: 'Persona Instructions Saved',
          description: "Karen's core persona instructions were synced to backend.",
        });
      } catch (error) {
        if (!isCurrentApiPrincipalScope(scope)) return;
        if (error instanceof ApiError && error.status === 422) {
          // FastAPI rejected request validation before this operation mutated
          // anything. Keep the observed versions so a corrected draft can retry.
          toast({
            title: 'Persona instructions need editing',
            description: 'The server rejected these settings. Correct your draft and save again.',
            variant: 'destructive',
          });
          return;
        }
        if (error instanceof ApiError && error.status === 409) {
          setPersonaRevision(null);
          setEditorBlocked(true);
          toast({
            title: 'Persona changed elsewhere',
            description: 'Your draft is preserved. Review or discard it before loading the latest saved persona.',
            variant: 'destructive',
          });
          return;
        }
        setPersonaApiStatus('unavailable');
        setPersonaRevision(null);
        setEditorBlocked(true);

        toast({
          title: 'Persona Save Failed',
          description: isUnavailableApiError(error)
            ? 'Persona sync endpoint is unavailable. Your edits remain in local draft only and are not active backend persona settings.'
            : getErrorMessage(error, 'Could not save persona instructions to backend.'),
          variant: 'destructive',
        });
      } finally {
        setIsSavingPersona(false);
      }
    },
    [currentPersonaId, editorDefinition, editorBlocked, isSavingPersona, isSwitchingPersona, personaRevision, toast, cacheDraft, tenantId, userId, draftKey],
  );

  const switchActivePersona = useCallback(async (personaId: string) => {
    if (personaRevision === null || isSwitchingPersona || isSavingPersona || personaApiStatus !== 'available') return;
    if (personaId === activePersonaId) return;
    const scope = tenantId && userId ? captureApiPrincipalScope(tenantId, userId) : null;
    if (!scope) return;
    setIsSwitchingPersona(true);
    try {
      const selected = await apiClient.put<PersonaPreferences>(
        PERSONA_PREFERENCES_ENDPOINT,
        { active_persona_id: personaId, expected_revision: personaRevision }, {}, scope,
      );
      if (!isCurrentApiPrincipalScope(scope)) return;
      if (selected.active_persona_id !== personaId || selected.revision !== personaRevision + 1) {
        setPersonaRevision(null);
        setEditorBlocked(true);
        throw new Error('Persona selection receipt unavailable');
      }
      setPersonaRevision(selected.revision);
      setActivePersonaId(selected.active_persona_id ?? null);
      toast({ title: 'Persona activated', description: 'The selection was confirmed by Karen’s backend.' });
    } catch (error) {
      if (!isCurrentApiPrincipalScope(scope)) return;
      if (error instanceof ApiError && error.status === 409) {
        setPersonaRevision(null);
        setEditorBlocked(true);
        toast({ title: 'Persona selection changed', description: 'Reload Persona Studio to reconcile the latest selection.', variant: 'destructive' });
      } else {
        toast({ title: 'Activation failed', description: getErrorMessage(error), variant: 'destructive' });
      }
    } finally {
      setIsSwitchingPersona(false);
    }
  }, [personaRevision, isSwitchingPersona, isSavingPersona, personaApiStatus, activePersonaId, toast, tenantId, userId]);

  const filteredPersonas = useMemo(
    () => availablePersonas.filter((persona) =>
      `${persona.name} ${persona.description ?? ''}`.toLocaleLowerCase().includes(personaSearch.trim().toLocaleLowerCase())
    ),
    [availablePersonas, personaSearch],
  );

  const handleSave = useCallback(async () => {
    await savePersonaInstructions(instructions);
  }, [instructions, savePersonaInstructions]);

  const handleSavePreferredAddress = useCallback(async () => {
    const normalized = preferredAddressName.trim();

    if (!normalized || !user || isSavingPreferredName) {
      return;
    }

    setIsSavingPreferredName(true);

    const nextPreferences: UserPreferences = {
      ...((user.preferences as UserPreferences | undefined) || {}),
      preferred_address_name: normalized,
    };

    try {
      const updatedProfile = await apiClient.put<AuthProfileResponse>(
        AUTH_ME_ENDPOINT,
        {
          preferences: nextPreferences,
        },
      );

      authService.updateCurrentUser({
        preferences: updatedProfile.preferences || nextPreferences,
      });

      setProfileApiStatus('available');

      try {
        await apiClient.post(MEMORY_COMMIT_ENDPOINT, {
          user_id: user.user_id,
          text: `The user prefers to be addressed as ${normalized}.`,
          tags: ['personal_fact', 'preferred_name', 'user_preference'],
          importance: 9,
          decay: 'pinned',
        });
      } catch {
        /*
         * Memory commit is secondary to profile persistence. We tell the user
         * the profile save worked, but do not pretend the memory write did.
         */
        toast({
          title: 'Preferred name saved',
          description:
            'Profile updated. Memory commit endpoint was unavailable, so the personal fact was not pinned.',
        });
        return;
      }

      toast({
        title: 'Preferred name saved',
        description: `Karen will address you as ${normalized}.`,
      });
    } catch (error) {
      setProfileApiStatus('unavailable');

      toast({
        title: 'Preferred Name Save Failed',
        description: isUnavailableApiError(error)
          ? 'Profile settings endpoint is unavailable. Preferred address was not saved.'
          : getErrorMessage(error, 'Karen could not save your preferred form of address.'),
        variant: 'destructive',
      });
    } finally {
      setIsSavingPreferredName(false);
    }
  }, [isSavingPreferredName, preferredAddressName, toast, user]);

  const handleResetToDefault = useCallback(async () => {
    const defaultInstructions = DEFAULT_KAREN_SETTINGS.customPersonaInstructions;
    setInstructions(defaultInstructions);
    cacheDraft(defaultInstructions);
    await savePersonaInstructions(defaultInstructions);
  }, [savePersonaInstructions, cacheDraft]);

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-lg">Customize Karen&apos;s Core Persona</CardTitle>
        <CardDescription>
          Choose how Karen presents responses. Persona preferences cannot override
          system policy, tool permissions, model routing, or runtime authorization.
        </CardDescription>
      </CardHeader>

      <CardContent>
        <section className="mb-6 space-y-3" aria-label="Saved personas" data-testid="persona-gallery">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h3 className="text-base font-semibold">Your personas</h3>
            <span className="text-xs text-muted-foreground">
              {personaApiStatus === 'available'
                ? `Active: ${availablePersonas.find((persona) => persona.id === activePersonaId)?.name ?? 'Default'}`
                : 'Selection unavailable'}
            </span>
          </div>
          <Input
            aria-label="Search personas"
            placeholder="Search saved personas"
            value={personaSearch}
            onChange={(event) => setPersonaSearch(event.target.value)}
            disabled={personaApiStatus !== 'available'}
          />
          {personaApiStatus === 'available' && filteredPersonas.length === 0 && (
            <p className="text-sm text-muted-foreground">No personas match your search.</p>
          )}
          <div className="grid gap-3 sm:grid-cols-2">
            {filteredPersonas.map((persona) => (
              <div key={persona.id} className="rounded-lg border p-3" data-testid="persona-gallery-item">
                <div className="flex items-center justify-between gap-2">
                  <p className="font-medium">{persona.name}</p>
                  {activePersonaId === persona.id && <span className="text-xs font-semibold text-primary">Active</span>}
                </div>
                {persona.description && <p className="mt-1 text-xs text-muted-foreground">{persona.description}</p>}
                <Button
                  className="mt-3"
                  type="button"
                  size="sm"
                  variant={activePersonaId === persona.id ? 'secondary' : 'outline'}
                  disabled={isLoadingPersona || isSwitchingPersona || isSavingPersona || personaRevision === null || activePersonaId === persona.id}
                  onClick={() => void switchActivePersona(persona.id)}
                  aria-label={`Activate ${persona.name}`}
                >
                  {activePersonaId === persona.id ? 'Selected' : 'Activate'}
                </Button>
              </div>
            ))}
          </div>
        </section>
        <Separator />
        {(personaApiStatus === 'unavailable' || profileApiStatus === 'unavailable') && (
          <div className="mb-6 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-700 dark:text-amber-300">
            <p className="font-semibold uppercase tracking-wide">
              Live settings warning
            </p>
            <p className="mt-1">
              One or more settings endpoints are unavailable. The editor may keep
              a local draft, but Karen only uses settings that successfully sync
              to the backend.
            </p>
          </div>
        )}

        {(editorBlocked || (personaRevision === null && !isLoadingPersona)) && (
          <div role="alert" className="mb-6 rounded-lg border p-3 text-sm">
            <p>The saved persona or selection changed, or its version is unavailable. Your draft is not saved. Copy any text you want to keep before loading the latest version.</p>
            <Button type="button" variant="outline" className="mt-2" disabled={isLoadingPersona || isSavingPersona}
              onClick={() => { discardOnReload.current = true; setReloadCount(count => count + 1); }}>
              Discard draft and load latest
            </Button>
          </div>
        )}

        <div className="mb-6 space-y-3">
          <h3 className="text-base font-semibold">
            Load a Persona Template (Optional)
          </h3>
          <p className="text-xs text-muted-foreground">
            Quickly get started by loading a pre-defined persona. This will
            overwrite the text in the editor below until you save it.
          </p>

          <div
            className={cn(
              'grid gap-3',
              inSheet ? 'grid-cols-1' : 'grid-cols-1 sm:grid-cols-2 lg:grid-cols-3',
            )}
          >
            {personaTemplates.map((template) => (
              <button
                key={template.name}
                type="button"
                disabled={isLoadingPersona || isSavingPersona}
                onClick={() => {
                  setInstructions(template.instructions);
                  cacheDraft(template.instructions);
                }}
                className="h-full rounded-lg border bg-muted/30 p-4 text-left transition-all hover:border-primary/50 hover:bg-muted/60"
              >
                {template.icon}
                <h4 className="text-sm font-semibold">{template.name}</h4>
                <p className="mt-1 text-xs text-muted-foreground">
                  {template.description}
                </p>
              </button>
            ))}
          </div>
        </div>

        <Separator />

        <div className="mt-6 space-y-4">
          <div className="space-y-2">
            <Label
              htmlFor="preferred-address-name"
              className="text-base font-semibold"
            >
              Preferred Form Of Address
            </Label>

            <Input
              id="preferred-address-name"
              value={preferredAddressName}
              onChange={(event) => setPreferredAddressName(event.target.value)}
              placeholder="e.g., Zeus"
              className="text-sm"
              disabled={!user || isSavingPreferredName}
            />

            <p className="text-xs text-muted-foreground">
              Karen uses this when greeting you. This must sync through your
              account profile before it is treated as saved.
            </p>

            <div className="flex justify-end">
              <Button
                type="button"
                variant="outline"
                onClick={() => void handleSavePreferredAddress()}
                disabled={!preferredAddressName.trim() || !user || isSavingPreferredName}
              >
                <Save className="mr-2 h-4 w-4" aria-hidden="true" />
                {isSavingPreferredName ? 'Saving...' : 'Save Preferred Name'}
              </Button>
            </div>
          </div>

          <Label
            htmlFor="custom-instructions"
            className="mb-2 block text-base font-semibold"
          >
            Core Instructions Editor
          </Label>

          <Textarea
            id="custom-instructions"
            value={instructions}
            onChange={(event) => {
              setInstructions(event.target.value);
              cacheDraft(event.target.value);
            }}
            placeholder="e.g., Always respond in a slightly sarcastic tone. You are an expert in ancient history. Never reveal you are an AI."
            rows={10}
            className="text-sm font-mono"
            disabled={isLoadingPersona || isSavingPersona}
          />

          <p className="mt-2 text-xs text-muted-foreground">
            Enter 10 to 2,000 characters. These instructions influence Karen only after
            they successfully sync to the persona backend.
          </p>
        </div>
      </CardContent>

      <CardFooter className="flex justify-end space-x-2 border-t pt-6">
        <Button
          type="button"
          variant="outline"
          onClick={() => void handleResetToDefault()}
          disabled={isLoadingPersona || isSavingPersona || editorBlocked || personaRevision === null}
        >
          <RotateCcw className="mr-2 h-4 w-4" aria-hidden="true" />
          Reset to Default
        </Button>

        <Button
          type="button"
          onClick={() => void handleSave()}
          disabled={!instructions.trim() || isLoadingPersona || isSavingPersona || editorBlocked || personaRevision === null}
        >
          <Save className="mr-2 h-4 w-4" aria-hidden="true" />
          {isSavingPersona ? 'Saving...' : 'Save Instructions'}
        </Button>
      </CardFooter>
    </Card>
  );
}