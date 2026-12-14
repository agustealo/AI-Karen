import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import PersonalFactsSettings from '@/components/settings/PersonalFactsSettings';

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  delete: vi.fn(),
  toast: vi.fn(),
  user: {
    user_id: 'user-1',
    tenant_id: 'tenant-1',
    email: 'klocal-a@example.invalid',
  },
}));

vi.mock('@/lib/api', () => ({
  apiClient: {
    get: mocks.get,
    post: mocks.post,
    delete: mocks.delete,
  },
}));

vi.mock('@/lib/useAuth', () => ({
  useAuth: () => ({ user: mocks.user }),
}));

vi.mock('@/hooks/use-toast', () => ({
  useToast: () => ({ toast: mocks.toast }),
}));

describe('PersonalFactsSettings canonical vertical slice', () => {
  beforeEach(() => {
    mocks.get.mockReset();
    mocks.post.mockReset();
    mocks.delete.mockReset();
    mocks.toast.mockReset();

    mocks.get.mockResolvedValue({
      status: 'ok',
      tenant_id: 'tenant-1',
      user_id: 'user-1',
      limit: 50,
      recent_profile_facts: [
        {
          fact_id: 'fact-name-1',
          attribute: 'preferred_name',
          value: 'Aria Vance',
          text: 'Aria Vance',
          category: 'identity',
          confidence: 0.99,
          status: 'active',
          created_at: '2026-12-14T10:00:00Z',
        },
      ],
      open_contradictions: [
        {
          contradiction_id: 'conflict-1',
          fact_key: 'residence_location',
          candidate_value: 'Portland vs Detroit',
          confidence: 0.85,
        },
      ],
    });
    mocks.post.mockResolvedValue({ status: 'ok' });
    mocks.delete.mockResolvedValue({ status: 'ok' });
  });

  afterEach(() => {
    cleanup();
  });

  it('loads personal facts from /api/memory/control/my-facts?limit=50 and renders facts and conflicts', async () => {
    render(<PersonalFactsSettings />);

    await waitFor(() => {
      expect(mocks.get).toHaveBeenCalledWith('/api/memory/control/my-facts?limit=50');
    });

    expect(await screen.findByText(/Aria Vance/)).toBeTruthy();
    expect(screen.getByText(/Portland vs Detroit/)).toBeTruthy();
    expect(
      mocks.get.mock.calls.some(([url]) => String(url).includes('/api/memory/facts')),
    ).toBe(false);
  });

  it('submits new personal facts through POST /api/memory/control/profile/correction', async () => {
    render(<PersonalFactsSettings />);

    await screen.findByText(/Aria Vance/);

    fireEvent.click(screen.getByRole('button', { name: /Add Memory/i }));
    const addInput = (await screen.findByPlaceholderText(
      /Primary executive directive/i,
    )) as HTMLTextAreaElement;
    fireEvent.change(addInput, {
      target: { value: 'I live in Portland, Oregon' },
    });
    fireEvent.click(screen.getByRole('button', { name: /INITIALIZE SYNC/i }));

    await waitFor(() => {
      expect(mocks.post).toHaveBeenCalledWith(
        '/api/memory/control/profile/correction',
        expect.objectContaining({
          tenant_id: 'tenant-1',
          user_id: 'user-1',
          correction_text: 'I live in Portland, Oregon',
        }),
      );
    });
  });

  it('deletes a personal fact through DELETE /api/memory/memory/{id} after confirmation', async () => {
    render(<PersonalFactsSettings />);

    await screen.findByText(/Aria Vance/);

    const actionBtn = screen.getByRole('button', { name: 'Open fact actions' });
    fireEvent.pointerDown(actionBtn, { button: 0, ctrlKey: false });
    fireEvent.click(actionBtn);
    const purgeItem = await screen.findByText(/Purge Memory/i);
    fireEvent.click(purgeItem);

    expect(await screen.findByText('Delete saved fact?')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm deletion' }));

    await waitFor(() => {
      expect(mocks.delete).toHaveBeenCalledWith('/api/memory/memory/fact-name-1');
    });
  });

  it('does not claim memory saved when correction endpoint returns disabled', async () => {
    mocks.post.mockResolvedValueOnce({
      status: 'disabled',
      result: { status: 'skipped', reason: 'Memory profile corrections are disabled' },
    });

    render(<PersonalFactsSettings />);
    await screen.findByText(/Aria Vance/);

    fireEvent.click(screen.getByRole('button', { name: /Add Memory/i }));
    const addInput = (await screen.findByPlaceholderText(
      /Primary executive directive/i,
    )) as HTMLTextAreaElement;
    fireEvent.change(addInput, {
      target: { value: 'My favorite color is teal' },
    });
    fireEvent.click(screen.getByRole('button', { name: /INITIALIZE SYNC/i }));

    await waitFor(() => {
      expect(mocks.toast).toHaveBeenCalledWith(
        expect.objectContaining({
          title: 'Memory Unavailable',
          variant: 'destructive',
        }),
      );
    });
    expect(screen.getByRole('button', { name: /INITIALIZE SYNC/i })).toBeTruthy();
  });

  it('does not claim deletion succeeded when backend returns success: false', async () => {
    mocks.delete.mockResolvedValueOnce({
      success: false,
      message: 'Vault deletion refused',
    });

    render(<PersonalFactsSettings />);
    await screen.findByText(/Aria Vance/);

    const actionBtn = screen.getByRole('button', { name: 'Open fact actions' });
    fireEvent.pointerDown(actionBtn, { button: 0, ctrlKey: false });
    fireEvent.click(actionBtn);
    fireEvent.click(await screen.findByText(/Purge Memory/i));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm deletion' }));

    await waitFor(() => {
      expect(mocks.toast).toHaveBeenCalledWith(
        expect.objectContaining({
          title: 'Delete Failed',
          variant: 'destructive',
        }),
      );
    });
  });
});
