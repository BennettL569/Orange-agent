import { cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';
import { authStore } from '../auth/authStore';

afterEach(() => {
  cleanup();
  localStorage.clear();
  window.sessionStorage.clear();
  authStore.reset();
  window.history.replaceState(null, '', '/');
});
