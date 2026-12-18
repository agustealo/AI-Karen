/** Transport contract for inert Expression metadata and saved desired preferences. */
export const EXPRESSION_DEFINITIONS_ENDPOINT = '/api/settings/model/expression/definitions';

export type DefinitionScope = 'system' | 'workspace' | 'personal';
export type PreferenceScope = 'personal' | 'workspace';
export type PreferenceMode = 'inherit' | 'disabled' | 'automatic' | 'custom';
export type BindingState = 'absent' | 'current' | 'stale' | 'not_applicable';
export type CapabilityRegistrationState = 'definition_disabled' | 'required_missing' | 'optional_missing' | 'registered';

/** Registry observation only: no model readiness, qualification or execution grant. */
export interface CapabilityRegistration {
  state: CapabilityRegistrationState;
  missing_required: string[];
  missing_optional: string[];
}

export interface ExpressionDefinition {
  scope: DefinitionScope;
  expression_id: string;
  version: number;
  name: string;
  purpose: string;
  required_capabilities: string[];
  optional_capabilities: string[];
  enabled: boolean;
  capability_registration: CapabilityRegistration;
  runtime_authorized: false;
}

export interface PreferenceChoice {
  mode: PreferenceMode;
  provider: string | null;
  model: string | null;
}

export interface BindingReceipt {
  revision: number;
  definition_version: number | null;
  state: BindingState;
  choice: PreferenceChoice;
}

export interface PreferenceReceipt {
  definition_scope: DefinitionScope;
  expression_id: string;
  definition_version: number;
  personal: BindingReceipt;
  workspace: BindingReceipt;
  desired: PreferenceChoice;
  source: 'personal' | 'workspace' | 'default' | 'definition_disabled' | 'stale_binding';
  can_manage_personal: boolean;
  can_manage_workspace: boolean;
  runtime_authorized: false;
}

export interface PreferenceWrite {
  expected_definition_version: number;
  expected_revision: number;
  mode: PreferenceMode;
  provider: string | null;
  model: string | null;
}

export const INHERIT_CHOICE: PreferenceChoice = { mode: 'inherit', provider: null, model: null };
const SCOPES = ['system', 'workspace', 'personal'] as const;
const MODES = ['inherit', 'disabled', 'automatic', 'custom'] as const;
const SOURCES = ['personal', 'workspace', 'default', 'definition_disabled', 'stale_binding'] as const;
const ID_PATTERN = /^[a-z][a-z0-9_-]{0,95}$/;
const CAPABILITY_PATTERN = /^[a-z][a-z0-9_.-]{0,127}$/;

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function boundedString(value: unknown, max: number, exact = false): value is string {
  return typeof value === 'string' && value.trim().length > 0 && value.length <= max &&
    (!exact || value === value.trim()) && !/[\x00-\x1f\x7f]/.test(value);
}

function version(value: unknown, minimum = 1): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum;
}

function capabilities(value: unknown): value is string[] {
  return Array.isArray(value) && value.length <= 32 &&
    value.every(item => typeof item === 'string' && CAPABILITY_PATTERN.test(item)) &&
    new Set(value).size === value.length;
}

function isCapabilityRegistration(
  value: unknown, enabled: boolean, required: string[], optional: string[],
): value is CapabilityRegistration {
  if (!isRecord(value) || !capabilities(value.missing_required) || !capabilities(value.missing_optional) ||
      !value.missing_required.every(id => required.includes(id)) ||
      !value.missing_optional.every(id => optional.includes(id))) return false;
  // Validate the server's disposition against its reported gaps and definition
  // lifecycle. Never infer actual registration from model inventory or hints.
  const expected: CapabilityRegistrationState = !enabled ? 'definition_disabled'
    : value.missing_required.length > 0 ? 'required_missing'
    : value.missing_optional.length > 0 ? 'optional_missing' : 'registered';
  return value.state === expected;
}

export function definitionKey(definition: Pick<ExpressionDefinition, 'scope' | 'expression_id'>): string {
  return definition.scope + ':' + definition.expression_id;
}

export function parseExpressionCatalog(value: unknown): ExpressionDefinition[] {
  if (!isRecord(value) || value.schema_version !== 1 || !Array.isArray(value.definitions) ||
      value.definitions.length > 256) throw new Error('Invalid Expression catalog');
  const seen = new Set<string>();
  const definitions: ExpressionDefinition[] = [];
  for (const row of value.definitions) {
    if (!isRecord(row) || !SCOPES.includes(row.scope as DefinitionScope) ||
        typeof row.expression_id !== 'string' || !ID_PATTERN.test(row.expression_id) ||
        row.expression_id === 'automatic' || !version(row.version) ||
        !boundedString(row.name, 100) || !boundedString(row.purpose, 1000) ||
        !capabilities(row.required_capabilities) || !capabilities(row.optional_capabilities) ||
        row.required_capabilities.some(id => (row.optional_capabilities as string[]).includes(id)) ||
        typeof row.enabled !== 'boolean' || row.runtime_authorized !== false ||
        !isCapabilityRegistration(row.capability_registration, row.enabled,
          row.required_capabilities, row.optional_capabilities) ||
        (row.expression_id === 'conversation' && (row.scope !== 'system' || !row.enabled))) {
      throw new Error('Invalid Expression definition');
    }
    const definition = row as unknown as ExpressionDefinition;
    const key = definitionKey(definition);
    if (seen.has(key)) throw new Error('Duplicate Expression definition');
    seen.add(key);
    definitions.push(definition);
  }
  if (!seen.has('system:conversation')) throw new Error('Foundational Expression missing');
  return definitions;
}

export function preferencePath(definition: Pick<ExpressionDefinition, 'scope' | 'expression_id'>): string {
  if (!SCOPES.includes(definition.scope) || !ID_PATTERN.test(definition.expression_id) ||
      ['automatic', 'conversation'].includes(definition.expression_id)) {
    throw new Error('Invalid specialized Expression');
  }
  return EXPRESSION_DEFINITIONS_ENDPOINT + '/' + definition.scope + '/' +
    encodeURIComponent(definition.expression_id) + '/preferences';
}

export function isPreferenceChoice(value: unknown): value is PreferenceChoice {
  if (!isRecord(value) || !MODES.includes(value.mode as PreferenceMode)) return false;
  return value.mode === 'custom'
    ? boundedString(value.provider, 100, true) && boundedString(value.model, 250, true) &&
      value.model.toLowerCase() !== 'auto'
    : value.provider === null && value.model === null;
}

function isBinding(value: unknown, definitionVersion: number, notApplicable: boolean): value is BindingReceipt {
  if (!isRecord(value) || !version(value.revision, 0) || !isPreferenceChoice(value.choice)) return false;
  if (notApplicable) return value.state === 'not_applicable' && value.revision === 0 &&
    value.definition_version === null && value.choice.mode === 'inherit';
  if (value.state === 'absent') return value.revision === 0 && value.definition_version === null &&
    value.choice.mode === 'inherit';
  if (!version(value.definition_version) || value.revision === 0) return false;
  return value.state === 'current' ? value.definition_version === definitionVersion
    : value.state === 'stale' && value.definition_version !== definitionVersion;
}

export function parsePreferenceReceipt(value: unknown, definition: ExpressionDefinition): PreferenceReceipt {
  if (!isRecord(value) || value.definition_scope !== definition.scope ||
      value.expression_id !== definition.expression_id || value.definition_version !== definition.version ||
      value.runtime_authorized !== false || typeof value.can_manage_personal !== 'boolean' ||
      typeof value.can_manage_workspace !== 'boolean' ||
      (definition.scope === 'personal' && value.can_manage_workspace) ||
      !isBinding(value.personal, definition.version, false) ||
      !isBinding(value.workspace, definition.version, definition.scope === 'personal') ||
      !isPreferenceChoice(value.desired) || value.desired.mode === 'inherit' ||
      !SOURCES.includes(value.source as PreferenceReceipt['source']) ||
      (['default', 'definition_disabled', 'stale_binding'].includes(value.source as string) &&
        value.desired.mode !== 'disabled')) {
    throw new Error('Invalid or changed Expression preference receipt');
  }
  const receipt = value as unknown as PreferenceReceipt;
  if (!hasConsistentDesiredSource(receipt, definition)) {
    throw new Error('Inconsistent desired preference receipt');
  }
  return receipt;
}

/**
 * Validate the backend projection's invariants, never choose or activate a
 * model in the browser. A receipt must not misstate the server's lifecycle,
 * revision fence, workspace ceiling, or source of the desired value.
 */
function hasConsistentDesiredSource(receipt: PreferenceReceipt, definition: ExpressionDefinition): boolean {
  const { personal, workspace, desired, source } = receipt;
  // The wire shape has already required disabled desired state for the
  // non-owner sources, and inherit for absent/not-applicable bindings.
  if (!definition.enabled) return source === 'definition_disabled';
  if (personal.state === 'stale' || workspace.state === 'stale') return source === 'stale_binding';

  const workspaceDisabled = workspace.state === 'current' && workspace.choice.mode === 'disabled';
  switch (source) {
    case 'personal':
      return !workspaceDisabled && personal.state === 'current' &&
        personal.choice.mode !== 'inherit' && samePreference(personal.choice, desired);
    case 'workspace':
      return workspace.state === 'current' && workspace.choice.mode !== 'inherit' &&
        (workspaceDisabled || personal.choice.mode === 'inherit') &&
        samePreference(workspace.choice, desired);
    case 'default':
      return personal.choice.mode === 'inherit' && workspace.choice.mode === 'inherit';
    default:
      // Enabled, current definitions cannot claim disabled/stale lifecycle.
      return false;
  }
}

export function canManagePreference(receipt: PreferenceReceipt, scope: PreferenceScope): boolean {
  return scope === 'personal' ? receipt.can_manage_personal
    : scope === 'workspace' && receipt.can_manage_workspace && receipt.workspace.state !== 'not_applicable';
}

export function samePreference(left: PreferenceChoice, right: PreferenceChoice): boolean {
  return left.mode === right.mode && left.provider === right.provider && left.model === right.model;
}

export function buildPreferenceWrite(
  receipt: PreferenceReceipt, definition: ExpressionDefinition, scope: PreferenceScope, choice: PreferenceChoice,
): PreferenceWrite {
  if (!canManagePreference(receipt, scope) || !isPreferenceChoice(choice) ||
      receipt.definition_scope !== definition.scope || receipt.expression_id !== definition.expression_id ||
      receipt.definition_version !== definition.version || receipt[scope].revision >= Number.MAX_SAFE_INTEGER ||
      (!definition.enabled && (choice.mode === 'automatic' || choice.mode === 'custom'))) {
    throw new Error('Expression preference cannot be saved');
  }
  return {
    expected_definition_version: definition.version, expected_revision: receipt[scope].revision,
    mode: choice.mode, provider: choice.provider, model: choice.model,
  };
}

export function confirmPreferenceWrite(
  value: unknown, definition: ExpressionDefinition, scope: PreferenceScope, submitted: PreferenceWrite,
): PreferenceReceipt {
  const receipt = parsePreferenceReceipt(value, definition);
  const saved = receipt[scope];
  if (saved.state !== 'current' || saved.definition_version !== submitted.expected_definition_version ||
      saved.revision !== submitted.expected_revision + 1 || !samePreference(saved.choice, submitted)) {
    throw new Error('Expression preference write was not confirmed');
  }
  return receipt;
}
