/**
 * Which saved thread to reopen after a refresh.
 *
 * ``stored`` is the last open thread for this space: a thread id, ``""`` when the
 * user asked for a blank chat, or ``null`` when nothing was saved yet.
 */
export function chooseThreadToRestore(
  threads: Array<{ id: string }>,
  stored: string | null
): string | null {
  if (stored === "") return null;
  if (stored && threads.some((thread) => thread.id === stored)) return stored;
  return threads[0]?.id ?? null;
}
