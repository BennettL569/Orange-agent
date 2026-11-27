import { cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';
import { authStore } from '../auth/authStore';

afterEach(() => {
  cleanup();
  localStorage.clear();
  authStore.reset();
  window.history.replaceState(null, '', '/');
});
