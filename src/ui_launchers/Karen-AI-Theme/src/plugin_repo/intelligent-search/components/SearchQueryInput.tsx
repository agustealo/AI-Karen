import React from 'react';
import { ArrowUp } from 'lucide-react';

interface SearchQueryInputProps {
  query: string;
  onQueryChange: (query: string) => void;
  onSubmit: () => void;
  disabled?: boolean;
  allowEmptyQuery?: boolean;
}

/**
 * One composer field. The question owns the space; the submit affordance sits
 * inside it, so discovery has a single obvious place to type.
 */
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
    <div className="relative">
      <textarea
        id="intelligent-search-query"
        ref={textareaRef}
        rows={2}
        aria-label="Search question"
        value={query}
        onChange={(e) => onQueryChange(e.target.value)}
        onKeyDown={handleKeyDown}
        disabled={disabled}
        placeholder="Ask anything — a question, a topic, or a link…"
        className="min-h-[80px] w-full resize-none rounded-xl border border-border/60 bg-background/80 px-4 pb-12 pr-24 pt-3 text-base leading-6 text-foreground shadow-inner outline-none transition-all placeholder:text-muted-foreground/70 focus:border-primary focus:ring-2 focus:ring-primary/30 disabled:opacity-50"
      />
      <div className="absolute bottom-2 right-2 flex items-center">
        <button
          type="button"
          onClick={onSubmit}
          disabled={disabled || (!query.trim() && !allowEmptyQuery)}
          aria-label="Search"
          className="inline-flex min-h-11 items-center gap-1.5 rounded-full bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground shadow-sm transition-colors hover:bg-primary/90 disabled:opacity-50 sm:min-h-9 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
        >
          Search
          <ArrowUp className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>
    </div>
  );
}
