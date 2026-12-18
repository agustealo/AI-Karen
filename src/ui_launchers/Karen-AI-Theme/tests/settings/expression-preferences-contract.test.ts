import { describe, expect, it } from 'vitest';
import {
  type BindingReceipt, type ExpressionDefinition, type PreferenceChoice, type PreferenceReceipt,
  buildPreferenceWrite, confirmPreferenceWrite, definitionKey,
  parseExpressionCatalog, parsePreferenceReceipt, preferencePath,
} from '@/lib/expression-preferences';

const coding: ExpressionDefinition = {
  scope: 'system', expression_id: 'coding', version: 2, name: 'Coding', purpose: 'Engineering assistance',
  required_capabilities: ['chat.generate'], optional_capabilities: [], enabled: true, runtime_authorized: false,
  capability_registration: { state: 'registered', missing_required: [], missing_optional: [] },
};
const conversation = { ...coding, expression_id: 'conversation', name: 'Conversation' };
const absent = { revision: 0, definition_version: null, state: 'absent' as const,
  choice: { mode: 'inherit' as const, provider: null, model: null } };
const receipt: PreferenceReceipt = {
  definition_scope: 'system', expression_id: 'coding', definition_version: 2,
  personal: absent, workspace: absent, desired: { mode: 'disabled', provider: null, model: null },
  source: 'default', can_manage_personal: true, can_manage_workspace: false, runtime_authorized: false,
};
const custom = { mode: 'custom' as const, provider: 'ollama', model: 'coder:7b' };

describe('scoped Expression preference transport', () => {
  it('keeps same-named definitions distinct and rejects duplicates', () => {
    const personal = { ...coding, scope: 'personal' };
    expect(parseExpressionCatalog({ schema_version: 1, definitions: [conversation, coding, personal] })
      .map(definitionKey)).toEqual(['system:conversation', 'system:coding', 'personal:coding']);
    expect(() => parseExpressionCatalog({ schema_version: 1, definitions: [conversation, coding, coding] })).toThrow();
    expect(() => parseExpressionCatalog({ schema_version: 1, definitions: [coding] })).toThrow();
  });

  it('preserves registration gaps and disabled-definition precedence without granting execution', () => {
    const definition = { ...coding, optional_capabilities: ['text.summarize'] };
    const cases = [
      { enabled: true, state: 'registered', missing_required: [], missing_optional: [] },
      { enabled: true, state: 'optional_missing', missing_required: [], missing_optional: ['text.summarize'] },
      { enabled: true, state: 'required_missing', missing_required: ['chat.generate'], missing_optional: ['text.summarize'] },
      { enabled: false, state: 'definition_disabled', missing_required: ['chat.generate'], missing_optional: ['text.summarize'] },
    ];
    for (const { enabled, ...capability_registration } of cases) {
      const row = { ...definition, enabled, capability_registration };
      expect(parseExpressionCatalog({ schema_version: 1, definitions: [conversation, row] })[1]).toEqual(row);
      expect(parseExpressionCatalog({ schema_version: 1, definitions: [conversation, row] })[1].runtime_authorized).toBe(false);
    }
  });

  it('fails closed for missing, malformed, contradictory or unrelated registration gaps', () => {
    const definition = { ...coding, optional_capabilities: ['text.summarize'] };
    const registered = coding.capability_registration;
    const cases = [
      undefined, null, 'registered', {},
      { ...registered, state: 'ready' },
      { ...registered, state: 'definition_disabled' },
      { ...registered, state: 'required_missing' },
      { ...registered, missing_required: ['chat.generate'] },
      { ...registered, state: 'optional_missing', missing_required: ['chat.generate'], missing_optional: ['text.summarize'] },
      { ...registered, state: 'required_missing', missing_required: ['text.summarize'] },
      { ...registered, state: 'optional_missing', missing_optional: ['chat.generate'] },
      { ...registered, state: 'required_missing', missing_required: ['chat.generate', 'chat.generate'] },
      { ...registered, state: 'optional_missing', missing_optional: ['unknown.capability'] },
      { ...registered, missing_optional: [42] },
    ];
    for (const capability_registration of cases) {
      expect(() => parseExpressionCatalog({ schema_version: 1, definitions: [conversation, { ...definition, capability_registration }] })).toThrow();
    }
    expect(() => parseExpressionCatalog({ schema_version: 1, definitions: [conversation, { ...coding, enabled: false }] })).toThrow();
    expect(() => parseExpressionCatalog({ schema_version: 1, definitions: [conversation, { ...coding, runtime_authorized: true }] })).toThrow();
  });

  it('rejects spoofed scope, version, grant, and missing management truth', () => {
    for (const patch of [{ definition_scope: 'workspace' }, { definition_version: 1 }, { runtime_authorized: true },
      { can_manage_personal: undefined }, { personal: { ...absent, revision: 1 } }]) {
      expect(() => parsePreferenceReceipt({ ...receipt, ...patch }, coding)).toThrow();
    }
    expect(() => preferencePath(conversation)).toThrow();
  });

  it('rejects inconsistent source and personal definition workspace permissions', () => {
    expect(() => parsePreferenceReceipt({ ...receipt, source: 'workspace', desired: custom }, coding)).toThrow();
    const personal = { ...coding, scope: 'personal' as const };
    expect(() => parsePreferenceReceipt({
      ...receipt, definition_scope: 'personal', can_manage_workspace: true,
      workspace: { ...absent, state: 'not_applicable' },
    }, personal)).toThrow();
  });

  it('validates the backend lifecycle, revision fence, workspace ceiling and desired source', () => {
    const disabled: PreferenceChoice = { mode: 'disabled', provider: null, model: null };
    const automatic: PreferenceChoice = { mode: 'automatic', provider: null, model: null };
    const binding = (choice: PreferenceChoice, state: 'current' | 'stale' = 'current'): BindingReceipt => ({
      state, revision: 1, definition_version: state === 'current' ? 2 : 1, choice,
    });
    const disabledDefinition: ExpressionDefinition = { ...coding, enabled: false,
      capability_registration: { state: 'definition_disabled', missing_required: [], missing_optional: [] } };
    const personalDefinition: ExpressionDefinition = { ...coding, scope: 'personal' };
    const cases: { definition: ExpressionDefinition; personal: BindingReceipt; workspace: BindingReceipt;
      source: PreferenceReceipt['source']; desired: PreferenceChoice }[] = [
      { definition: disabledDefinition, personal: binding(custom), workspace: binding(custom, 'stale'),
        source: 'definition_disabled', desired: disabled },
      { definition: coding, personal: binding(custom), workspace: binding(disabled, 'stale'),
        source: 'stale_binding', desired: disabled },
      { definition: coding, personal: binding(custom, 'stale'), workspace: binding(disabled),
        source: 'stale_binding', desired: disabled },
      { definition: coding, personal: binding(custom), workspace: binding(disabled),
        source: 'workspace', desired: disabled },
      { definition: coding, personal: binding(disabled), workspace: binding(disabled),
        source: 'workspace', desired: disabled },
      { definition: coding, personal: binding(custom), workspace: binding(automatic),
        source: 'personal', desired: custom },
      { definition: coding, personal: binding(custom), workspace: binding(custom),
        source: 'personal', desired: custom },
      { definition: coding, personal: binding(disabled), workspace: binding(automatic),
        source: 'personal', desired: disabled },
      { definition: coding, personal: binding(absent.choice), workspace: binding(automatic),
        source: 'workspace', desired: automatic },
      { definition: coding, personal: absent, workspace: binding(custom),
        source: 'workspace', desired: custom },
      { definition: coding, personal: binding(absent.choice), workspace: binding(absent.choice),
        source: 'default', desired: disabled },
      { definition: personalDefinition, personal: binding(custom), workspace: { ...absent, state: 'not_applicable' },
        source: 'personal', desired: custom },
      { definition: personalDefinition, personal: absent, workspace: { ...absent, state: 'not_applicable' },
        source: 'default', desired: disabled },
    ];
    const sources: PreferenceReceipt['source'][] = ['personal', 'workspace', 'default', 'definition_disabled', 'stale_binding'];
    for (const { definition, ...projection } of cases) {
      const valid = { ...receipt, definition_scope: definition.scope, ...projection };
      expect(parsePreferenceReceipt(valid, definition)).toEqual(valid);
      // Even an equal choice from the wrong scope, or a disabled choice
      // attributed to a false lifecycle/default, is not the server projection.
      for (const source of sources.filter(item => item !== valid.source)) {
        const desired = source === 'personal' || source === 'workspace'
          ? valid[source].choice : disabled;
        expect(() => parsePreferenceReceipt({ ...valid, source, desired }, definition)).toThrow();
      }
    }
  });

  it('rejects an advanced binding when the write receipt misstates the workspace ceiling', () => {
    const submitted = buildPreferenceWrite(receipt, coding, 'personal', custom);
    const impossible: PreferenceReceipt = { ...receipt,
      personal: { revision: 1, definition_version: 2, state: 'current', choice: custom },
      workspace: { revision: 1, definition_version: 2, state: 'current',
        choice: { mode: 'disabled', provider: null, model: null } },
      desired: custom, source: 'personal',
    };
    expect(() => confirmPreferenceWrite(impossible, coding, 'personal', submitted)).toThrow();
    // The committed personal desired binding may coexist with a workspace
    // ceiling. Correct receipts still confirm the write without activation.
    expect(confirmPreferenceWrite({ ...impossible, desired: impossible.workspace.choice,
      source: 'workspace' }, coding, 'personal', submitted).personal.choice).toEqual(custom);
  });

  it('writes only the observed exact role revision and concrete choice', () => {
    expect(buildPreferenceWrite(receipt, coding, 'personal', custom)).toEqual({
      expected_definition_version: 2, expected_revision: 0, mode: 'custom', provider: 'ollama', model: 'coder:7b',
    });
    expect(() => buildPreferenceWrite(receipt, coding, 'workspace', custom)).toThrow();
    expect(() => buildPreferenceWrite(receipt, coding, 'personal', { ...custom, model: 'auto' })).toThrow();
    expect(() => buildPreferenceWrite(receipt, { ...coding, enabled: false }, 'personal', custom)).toThrow();
  });

  it('requires a matching committed current binding with revision advanced once', () => {
    const payload = buildPreferenceWrite(receipt, coding, 'personal', custom);
    const saved = { ...receipt,
      personal: { revision: 1, definition_version: 2, state: 'current', choice: custom },
      desired: custom, source: 'personal',
    };
    expect(confirmPreferenceWrite(saved, coding, 'personal', payload).personal.revision).toBe(1);
    expect(() => confirmPreferenceWrite(receipt, coding, 'personal', payload)).toThrow();
    expect(() => confirmPreferenceWrite({ ...saved, personal: { ...saved.personal, revision: 2 } },
      coding, 'personal', payload)).toThrow();
    expect(() => confirmPreferenceWrite({ ...saved, personal: { ...saved.personal, choice: { ...custom, model: 'other' } } },
      coding, 'personal', payload)).toThrow();
  });

  it('accepts a stale binding only with its old version, and rebinds with the current version', () => {
    const stale = parsePreferenceReceipt({
      ...receipt, source: 'stale_binding',
      personal: { revision: 4, definition_version: 1, state: 'stale', choice: custom },
    }, coding);
    expect(buildPreferenceWrite(stale, coding, 'personal', custom)).toMatchObject({
      expected_revision: 4, expected_definition_version: 2,
    });
    expect(() => parsePreferenceReceipt({
      ...stale, personal: { ...stale.personal, definition_version: 2 },
    }, coding)).toThrow();
  });
});
