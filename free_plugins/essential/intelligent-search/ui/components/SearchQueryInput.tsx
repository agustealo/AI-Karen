import React from 'react';
import { Sparkles } from 'lucide-react';

interface SearchQueryInputProps {
  query: string;
  onQueryChange: (query: string) => void;
  onSubmit: () => void;
  disabled?: boolean;
  allowEmptyQuery?: boolean;
}

export function SearchQueryInput({ query, onQueryChange, onSubmit, disabled, allowEmptyQuery = false }: SearchQueryInputProps) {
  const textareaRef = React.useRef<HTMLTextAreaElement>(null);

  React.useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 240)}px`;
  }, [query]);

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      if (!disabled && (query.trim() || allowEmptyQuery)) onSubmit();
    }
  };

  return (
    <div className="space-y-3 rounded-3xl border border-border/60 bg-card/80 p-4 shadow-sm">
      <div className="flex items-center gap-2 text-[11px] uppercase tracking-[0.28em] text-muted-foreground">
        <Sparkles className="h-3.5 w-3.5 text-primary" />
        Live query
      </div>
      <label htmlFor="intelligent-search-query" className="text-sm font-medium text-foreground">Query</label>
      <div className="relative">
        <textarea
          id="intelligent-search-query"
          ref={textareaRef}
          rows={2}
          value={query}
          onChange={(e) => onQueryChange(e.target.value)}
          onKeyDown={handleKeyDown}
          disabled={disabled}
          placeholder="Ask a research question…"
          className="min-h-[88px] w-full resize-none rounded-2xl border border-border/60 bg-background/80 px-4 pb-12 pr-24 pt-4 text-sm text-foreground shadow-inner outline-none transition-all placeholder:text-muted-foreground/70 focus:border-primary focus:ring-2 focus:ring-primary/30 disabled:opacity-50"
        />
        <div className="absolute bottom-2 right-2 flex items-center">
          <button
            type="button"
            onClick={onSubmit}
            disabled={disabled || (!query.trim() && !allowEmptyQuery)}
            className="inline-flex items-center gap-2 rounded-xl bg-primary px-3 py-2 text-xs font-semibold text-primary-foreground shadow-[0_10px_24px_rgba(0,0,0,0.18)] transition-all hover:bg-primary/90 disabled:opacity-50"
          >
            Search
          </button>
        </div>
      </div>
      <p className="text-xs leading-5 text-muted-foreground">
        Press Enter to search · Shift+Enter for a new line. Karen reports what the search actually retrieved.
      </p>
    </div>
  );
}
