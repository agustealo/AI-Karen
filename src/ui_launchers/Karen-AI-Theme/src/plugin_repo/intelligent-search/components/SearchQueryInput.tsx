import React from 'react';

interface SearchQueryInputProps {
  query: string;
  onQueryChange: (query: string) => void;
  onSubmit: () => void;
  disabled?: boolean;
  allowEmptyQuery?: boolean;
  compact?: boolean;
}

/**
 * One composer field. The question owns the space; submission is owned by the
 * composer's action row (KIS-UX-12G fix: no absolutely-positioned overlay, so
 * the submit control can never collide with the footer actions). Enter still
 * submits from the field.
 */
export function SearchQueryInput({ query, onQueryChange, onSubmit, disabled, allowEmptyQuery = false, compact = false }: SearchQueryInputProps) {
  const textareaRef = React.useRef<HTMLTextAreaElement>(null);

  React.useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, compact ? 120 : 240)}px`;
  }, [query, compact]);

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      if (!disabled && (query.trim() || allowEmptyQuery)) onSubmit();
    }
  };

  return (
    <textarea
      id="intelligent-search-query"
      ref={textareaRef}
      rows={compact ? 1 : 2}
      aria-label="Search question"
      value={query}
      onChange={(e) => onQueryChange(e.target.value)}
      onKeyDown={handleKeyDown}
      disabled={disabled}
      placeholder="Ask anything — a question, a topic, or a link…"
      className={compact
        ? 'block min-h-[42px] w-full resize-none rounded-lg border border-border/60 bg-background/80 px-3 py-2 text-sm leading-6 text-foreground shadow-inner outline-none transition-all placeholder:text-muted-foreground/70 focus:border-primary focus:ring-2 focus:ring-primary/30 disabled:opacity-50'
        : 'block min-h-[80px] w-full resize-none rounded-xl border border-border/60 bg-background/80 px-4 pb-3 pt-3 text-base leading-6 text-foreground shadow-inner outline-none transition-all placeholder:text-muted-foreground/70 focus:border-primary focus:ring-2 focus:ring-primary/30 disabled:opacity-50'}
    />
  );
}
