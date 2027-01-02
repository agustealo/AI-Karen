/** Authenticated, opt-in persona catalog projection from the preferences owner. */
export const PERSONA_CONFIGURATION_ENDPOINT = "/api/personas/preferences/me?include_personas=true";

export interface PersonaRecord {
  id: string;
  name: string;
  description?: string | null;
  system_prompt: string;
  is_system_persona: boolean;
  is_active: boolean;
  updated_at: string;
}

export interface PersonaConfiguration {
  revision: number;
  user_id: string;
  tenant_id: string;
  active_persona_id: string | null;
  show_persona_selector: boolean;
  available_personas: PersonaRecord[];
}

export const validDefinitionVersion = (value: unknown): value is string =>
  typeof value === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?$/.test(value);

export const validSelectionRevision = (value: unknown): value is number =>
  typeof value === "number" && Number.isSafeInteger(value) && value >= 0;

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isPersona(value: unknown): value is PersonaRecord {
  return isRecord(value) &&
    typeof value.id === "string" && value.id.length > 0 &&
    typeof value.name === "string" &&
    typeof value.system_prompt === "string" &&
    (value.description === undefined || value.description === null ||
      typeof value.description === "string") &&
    typeof value.is_system_persona === "boolean" &&
    typeof value.is_active === "boolean" &&
    validDefinitionVersion(value.updated_at);
}

/** Fail closed: a preference token without its observed catalog is not editable. */
export function parsePersonaConfiguration(value: unknown): PersonaConfiguration {
  if (!isRecord(value) || !validSelectionRevision(value.revision) ||
      typeof value.user_id !== "string" || !value.user_id ||
      typeof value.tenant_id !== "string" || !value.tenant_id ||
      !(value.active_persona_id === null || typeof value.active_persona_id === "string") ||
      typeof value.show_persona_selector !== "boolean" ||
      !Array.isArray(value.available_personas) ||
      !value.available_personas.every(isPersona)) {
    throw new Error("Persona configuration unavailable");
  }
  const all = value.available_personas;
  const personas = all.filter((persona) => persona.is_active);
  if (new Set(all.map((persona) => persona.id)).size !== all.length ||
      (value.active_persona_id !== null &&
        !personas.some((persona) => persona.id === value.active_persona_id))) {
    throw new Error("Persona configuration unavailable");
  }
  return {
    revision: value.revision,
    user_id: value.user_id,
    tenant_id: value.tenant_id,
    active_persona_id: value.active_persona_id,
    show_persona_selector: value.show_persona_selector,
    available_personas: personas,
  };
}
