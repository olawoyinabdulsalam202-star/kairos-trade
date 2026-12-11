import assert from 'node:assert/strict';
import viteConfig from './vite.config.js';

const secretName = 'SUPABASE_SERVICE_KEY';
const sentinel = 'server-only-test-secret-do-not-expose';
const previous = process.env[secretName];
process.env[secretName] = sentinel;

try {
  const config = viteConfig({ mode: 'test' });
  const expected = [
    'import.meta.env.VITE_API_BASE_URL',
    'import.meta.env.VITE_SUPABASE_ANON_KEY',
    'import.meta.env.VITE_SUPABASE_URL',
  ];

  assert.deepEqual(Object.keys(config.define).sort(), expected.sort(),
    'only explicitly approved browser environment values are defined');
  assert.deepEqual(config.envPrefix, [], 'Vite does not automatically expose prefixed env vars');
  assert.equal(Object.values(config.define).includes(JSON.stringify(sentinel)), false,
    'the server service key is never passed to browser code');
  process.stdout.write('3 frontend environment safety checks passed.\n');
} finally {
  if (previous === undefined) delete process.env[secretName];
  else process.env[secretName] = previous;
}
