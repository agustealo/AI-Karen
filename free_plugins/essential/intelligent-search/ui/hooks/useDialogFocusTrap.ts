import React from 'react';

/**
 * Contains focus inside an open dialog and restores the page scroll lock when
 * it closes. Used by the narrow-width evidence inspector, which is a real
 * modal (`role="dialog"`, `aria-modal="true"`), not a side pane.
 *
 * KIS-UX-12I: the dialog also takes focus when it opens and listens for Escape
 * at the document level. A viewport change can mount the dialog while focus is
 * still on the (now unmounted) inline pane; without this, Escape reached the
 * page instead of the dialog and the modal could not be dismissed.
 */
export function useDialogFocusTrap(
  ref: React.RefObject<HTMLElement | null>,
  active: boolean,
  onEscape?: () => void,
) {
  React.useEffect(() => {
    if (!active) return;
    const dialog = ref.current;
    if (!dialog) return;

    if (!dialog.contains(document.activeElement)) {
      dialog.focus();
    }

    const focusable = () => Array.from(
      dialog.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ),
    );

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Tab') return;
      const items = focusable();
      if (items.length === 0) {
        event.preventDefault();
        dialog.focus();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      const current = document.activeElement;
      if (event.shiftKey && (current === first || current === dialog)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && current === last) {
        event.preventDefault();
        first.focus();
      }
    };

    const onDocumentKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onEscape?.();
    };

    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    dialog.addEventListener('keydown', onKeyDown);
    document.addEventListener('keydown', onDocumentKeyDown);
    return () => {
      dialog.removeEventListener('keydown', onKeyDown);
      document.removeEventListener('keydown', onDocumentKeyDown);
      document.body.style.overflow = previousOverflow;
    };
  }, [ref, active, onEscape]);
}
