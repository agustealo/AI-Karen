import { describe, expect, it } from 'vitest';
import {
  type ExpressionDefinition, type PreferenceReceipt,
  buildPreferenceWrite, confirmPreferenceWrite, definitionKey,
  parseExpressionCatalog, parsePreferenceReceipt, preferencePath,
} from '@/lib/expression-preferences';

const coding: ExpressionDefinition = {
  scope: 'system', expression_id: 'coding', version: 2, name: 'Coding', purpose: 'Engineering assistance',
  required_capabilities: ['chat.generate'], optional_capabilities: [], enabled: true, runtime_authorized: false,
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
