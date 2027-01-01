/** An input method takes this key, for example Escape to drop what is being composed. Safari says so only by the code. */
export const isComposing = (e: Pick<KeyboardEvent, 'isComposing' | 'keyCode'>): boolean => e.isComposing || e.keyCode === 229;
