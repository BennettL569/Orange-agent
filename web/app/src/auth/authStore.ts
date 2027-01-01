/**
 * Session state outside React: the API client reports 401s here (any request), AuthGate renders
 * the "run `orange web` again" page.
 */
type Listener = () => void;
/** `ended`: a request was refused, in the middle of anything. `signed_out`: the user left. */
type Unauthorized = false | 'ended' | 'signed_out';

let unauthorized: Unauthorized = false;
let session = 0;
const listeners = new Set<Listener>();

export const authStore = {
  get unauthorized() {
    return unauthorized;
  },
  /** Another number after every sign-in: what the end of the last session stopped starts again. */
  get session() {
    return session;
  },
  markUnauthorized(why: 'ended' | 'signed_out' = 'ended') {
    if (unauthorized === 'signed_out' || unauthorized === why) return;
    unauthorized = why;
    for (const l of listeners) l();
  },
  reset() {
    unauthorized = false;
    session += 1;
    for (const l of listeners) l();
  },
  subscribe(listener: Listener): () => void {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
};
