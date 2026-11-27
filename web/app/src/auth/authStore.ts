/**
 * Session state outside React: the API client reports 401s here (any request), AuthGate renders
 * the "run `orange web` again" page.
 */
type Listener = (unauthorized: boolean) => void;

let unauthorized = false;
const listeners = new Set<Listener>();

export const authStore = {
  get unauthorized() {
    return unauthorized;
  },
  markUnauthorized() {
    if (unauthorized) return;
    unauthorized = true;
    for (const l of listeners) l(true);
  },
  reset() {
    unauthorized = false;
    for (const l of listeners) l(false);
  },
  subscribe(listener: Listener): () => void {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
};
