import assert from 'node:assert/strict';
import test from 'node:test';
import {
  applyVerdictRule,
  askStructured,
  responseSchemas,
  trendsById,
  validateBrief,
  validateVerdict,
} from '../src/ai.js';
import {
  cacheTimeout,
  checkModelAvailable,
  identity,
  parseCache,
} from '../src/aiCache.js';

const trend = trendsById.get('matcha');
if (!trend) throw new Error('Fiche matcha absente');

test('identité du cache liée à la fiche, au modèle et à l’opération', () => {
  const key = identity(trend, 'verdict', 'ollama:11434', 'model-a');
  assert.notEqual(
    key.id,
    identity(trend, 'brief', 'ollama:11434', 'model-a').id,
  );
  assert.notEqual(
    key.id,
    identity(trend, 'verdict', 'ollama:11434', 'model-b').id,
  );
  assert.notEqual(
    key.id,
    identity(
      { ...trend, hook: `${trend.hook} modifié` },
      'verdict',
      'ollama:11434',
      'model-a',
    ).id,
  );
  assert.throws(() => parseCache({ version: 1, entries: [{ id: key.id }] }));
});

test('validation des réponses et restriction du verdict', () => {
  assert.throws(
    () => validateBrief({ pourquoi: '', fenetre: 3 }, trend),
    /pourquoi.*fenetre.*reserve/,
  );
  assert.throws(() =>
    validateBrief(
      {
        pourquoi: 'Une tendance avec 987654321 adeptes.',
        fenetre: 'À confirmer',
        reserve: 'À vérifier',
      },
      trend,
    ),
  );
  const answer = validateVerdict(
    {
      verdict: 'Suivre',
      justification: 'La tendance mérite observation.',
      limites: 'À vérifier.',
    },
    trend,
  );
  const limited = { ...trend, sources: [] };
  assert.equal(applyVerdictRule(answer, limited).verdict, 'Observer');
});

test('délai configurable hors ligne sans modifier le délai interactif', async (t) => {
  assert.equal(cacheTimeout(undefined), 180_000);
  assert.equal(cacheTimeout('300000'), 300_000);
  for (const invalid of ['', '0', '-1', '1.5', '4294967296', 'abc']) {
    assert.throws(() => cacheTimeout(invalid), /AI_CACHE_TIMEOUT_MS/);
  }
  const originalUrl = process.env.AI_BASE_URL;
  const originalModel = process.env.AI_MODEL;
  process.env.AI_BASE_URL = 'http://localhost:11434/v1';
  process.env.AI_MODEL = 'llama3.2:1b';
  t.after(() => {
    if (originalUrl === undefined) delete process.env.AI_BASE_URL;
    else process.env.AI_BASE_URL = originalUrl;
    if (originalModel === undefined) delete process.env.AI_MODEL;
    else process.env.AI_MODEL = originalModel;
  });
  const delays: number[] = [];
  t.mock.method(AbortSignal, 'timeout', (ms) => {
    delays.push(ms);
    return new AbortController().signal;
  });
  const urls: string[] = [];
  const formats: unknown[] = [];
  t.mock.method(globalThis, 'fetch', async (input, init) => {
    urls.push(String(input));
    const body = JSON.parse(String(init?.body)) as {
      response_format: unknown;
    };
    formats.push(body.response_format);
    return Response.json({ choices: [{ message: { content: '{}' } }] });
  });
  await askStructured('test', {});
  await askStructured(
    'test',
    {},
    cacheTimeout(undefined),
    responseSchemas.brief,
  );
  assert.deepEqual(delays, [20_000, 180_000]);
  assert.deepEqual(urls, [
    'http://localhost:11434/v1/chat/completions',
    'http://localhost:11434/v1/chat/completions',
  ]);
  assert.deepEqual(formats, [
    { type: 'json_object' },
    {
      type: 'json_schema',
      json_schema: {
        name: 'reponse',
        strict: true,
        schema: responseSchemas.brief,
      },
    },
  ]);
});

test('prévol : fournisseur inaccessible ou modèle absent signalé', async (t) => {
  let attempts = 0;
  t.mock.method(globalThis, 'fetch', async (input) => {
    assert.equal(String(input), 'http://ollama:11434/v1/models');
    attempts++;
    if (attempts === 1) throw new Error('connexion impossible');
    return Response.json({
      data: [{ id: attempts === 2 ? 'autre-modele' : 'llama3.2:1b' }],
    });
  });
  await assert.rejects(
    checkModelAvailable('http://ollama:11434/v1', 'llama3.2:1b', ''),
    /inaccessible/,
  );
  await assert.rejects(
    checkModelAvailable('http://ollama:11434/v1', 'llama3.2:1b', ''),
    /Modèle llama3.2:1b absent/,
  );
  await checkModelAvailable('http://ollama:11434/v1', 'llama3.2:1b', '');
});
