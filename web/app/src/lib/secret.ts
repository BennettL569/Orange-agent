/**
 * A credential typed by the user, handed to a mutation without becoming readable mutation state.
 *
 * TanStack Query keeps `variables` in the MutationCache (and on the observer) after the request;
 * wrapping the key means the cached object holds only this box, and `take()` empties it at send
 * time. Serialising it never reveals the value.
 */
export class OneTimeSecret {
  #value: string | undefined;

  constructor(value: string | null | undefined) {
    this.#value = value ? value : undefined;
  }

  get present(): boolean {
    return this.#value !== undefined;
  }

  /** The value, once; afterwards `undefined`. */
  take(): string | undefined {
    const value = this.#value;
    this.#value = undefined;
    return value;
  }

  toJSON(): string {
    return '[secret]';
  }

  toString(): string {
    return '[secret]';
  }
}
