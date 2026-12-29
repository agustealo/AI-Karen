import React from 'react';
import { MODE_CONFIG, ModeConfigItem } from '../configs/modeConfig';
import { SearchModeId } from '../types';

interface ModeSelectorProps {
  currentMode: SearchModeId;
  onModeChange: (mode: SearchModeId) => void;
  disabled?: boolean;
  /**
   * Compact investigation bar: the same capabilities, as one labelled select
   * in the composer row, instead of eight pills competing for a second row.
   */
  compact?: boolean;
}

/**
 * Capability pills rather than a native select: every search capability stays
 * visible, so choosing one is a single, labeled press.
 */
export function ModeSelector({ currentMode, onModeChange, disabled, compact = false }: ModeSelectorProps) {
  const modes = Object.entries(MODE_CONFIG) as [SearchModeId, ModeConfigItem][];

  if (compact) {
    return (
      <select
        aria-label="Search capability"
        value={currentMode}
        disabled={disabled}
        onChange={(event) => onModeChange(event.target.value as SearchModeId)}
        className="min-h-11 max-w-36 rounded-lg border border-border/60 bg-background px-2 py-1 text-xs font-medium text-foreground sm:min-h-9 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent disabled:cursor-not-allowed disabled:opacity-50"
      >
        {modes.map(([mode, config]) => (
          <option key={mode} value={mode}>{config.label}</option>
        ))}
      </select>
    );
  }

  return (
    <div role="group" aria-label="Search capability" className="flex min-w-0 flex-wrap gap-1">
      {modes.map(([mode, config]) => {
        const selected = mode === currentMode;
        return (
          <button
            key={mode}
            type="button"
            aria-pressed={selected}
            disabled={disabled}
            onClick={() => onModeChange(mode)}
            className={`min-h-11 rounded-full px-2.5 py-1 text-xs font-medium transition-colors sm:min-h-9 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent disabled:cursor-not-allowed disabled:opacity-50 ${
              selected
                ? 'bg-primary text-primary-foreground'
                : 'text-muted-foreground hover:bg-muted/70 hover:text-foreground'
            }`}
          >
            {config.label}
          </button>
        );
      })}
    </div>
  );
}
