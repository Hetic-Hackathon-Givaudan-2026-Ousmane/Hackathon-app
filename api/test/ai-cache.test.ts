import assert from 'node:assert/strict';
import test from 'node:test';
import {
  applyVerdictRule,
  askStructured,
  fallbackVerdict,
  renderBriefSelection,
  renderVerdictSelection,
  responseSchemas,
  schemaFor,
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
      justification:
        'Je recommande Suivre parce que «Boissons au matcha très présentes dans les vidéos de cafés» est publié par «Veille simulée» en mai 2026 et les sources montrent un signal répété.',
      limites:
        'Ce signal est simulé et ne constitue pas un fait réel ; la source presse est un récit.',
    },
    trend,
  );
  assert.throws(
    () =>
      validateVerdict(
        {
          verdict: 'Suivre',
          justification:
            'Je recommande Suivre parce que la hausse du signal est intéressante.',
          limites: 'Données simulées.',
        },
        trend,
      ),
    /source de la fiche/,
  );
  assert.throws(
    () =>
      validateVerdict(
        {
          verdict: 'Suivre',
          justification:
            'Je recommande Ignorer parce que «Boissons au matcha très présentes dans les vidéos de cafés» est publié par «Veille simulée».',
          limites: 'Données simulées.',
        },
        trend,
      ),
    /expliquer le verdict/,
  );
  const limited = { ...trend, sources: [] };
  assert.equal(applyVerdictRule(answer, limited).verdict, 'Observer');
});

test('brief : opportunité sourcée, action et réserves exigées', () => {
  const chocolate = trendsById.get('chocolat-dubai-pistache');
  if (!chocolate) throw new Error('Fiche chocolat absente');
  const source = chocolate.sources[2];
  const brief = {
    pourquoi: `La piste de test produit s’appuie sur «${source.excerpt}», publié par «${source.outlet}».`,
    fenetre:
      'À confirmer : vérifier le calendrier et tester un concept avant toute décision.',
    reserve:
      'Le délai goût vers parfum reste à confirmer et la source parfum est un récit.',
  };
  assert.deepEqual(validateBrief(brief, chocolate), brief);
  assert.throws(
    () =>
      validateBrief(
        {
          ...brief,
          pourquoi: 'Une piste intéressante à explorer sans source citée.',
        },
        chocolate,
      ),
    /source de la fiche/,
  );
  assert.throws(
    () =>
      validateBrief(
        {
          ...brief,
          fenetre: 'Cette semaine, lancer un produit.',
        },
        chocolate,
      ),
    /commencer par « À confirmer »/,
  );
});

test('rendu déterministe : citation factuelle et réserves préservées', () => {
  const chocolate = trendsById.get('chocolat-dubai-pistache');
  if (!chocolate) throw new Error('Fiche chocolat absente');
  const verdictSchema = schemaFor('verdict', chocolate);
  assert.deepEqual(verdictSchema.properties.sourceIndex, {
    type: 'integer',
    enum: [2, 1, 0],
  });
  const verdict = renderVerdictSelection(
    { verdict: 'Observer', sourceIndex: 1 },
    chocolate,
  );
  assert.match(verdict.justification, /Pic de recherches Google, mars 2025/);
  assert.match(verdict.justification, /Gulf News/);
  assert.match(
    verdict.limites,
    /récit.*ne prouve pas un usage courant en parfumerie/,
  );
  assert.match(verdict.limites, /délai goût vers parfum reste à confirmer/);
  assert.doesNotMatch(verdict.limites, /simulée/i);
  assert.throws(
    () =>
      renderVerdictSelection({ verdict: 'Suivre', sourceIndex: 3 }, chocolate),
    /source non factuelle/,
  );

  const brief = renderBriefSelection(
    {
      opportunite: 'explorer_relais_parfum',
      action: 'verifier_sources',
      sourceIndex: 1,
    },
    chocolate,
  );
  assert.match(brief.pourquoi, /Piste métier/);
  assert.match(brief.pourquoi, /Pic de recherches Google, mars 2025/);
  assert.match(brief.fenetre, /^À confirmer/);
  assert.match(brief.fenetre, /vérifier les sources/);
  assert.match(brief.reserve, /récit/);
  assert.match(brief.reserve, /délai goût vers parfum/);

  const matcha = trendsById.get('matcha');
  if (!matcha) throw new Error('Fiche matcha absente');
  const simulatedVerdict = renderVerdictSelection(
    { verdict: 'Observer', sourceIndex: 0 },
    matcha,
  );
  assert.match(simulatedVerdict.limites, /simulée/);
  assert.match(simulatedVerdict.limites, /récit/);
  assert.equal(
    applyVerdictRule({ ...simulatedVerdict, verdict: 'Suivre' }, matcha)
      .verdict,
    'Observer',
  );
  assert.equal(fallbackVerdict(matcha).source, 'secours');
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
  t.mock.method(AbortSignal, 'timeout', (ms: number) => {
    delays.push(ms);
    return new AbortController().signal;
  });
  const urls: string[] = [];
  const formats: unknown[] = [];
  t.mock.method(
    globalThis,
    'fetch',
    async (input: URL | RequestInfo, init?: RequestInit) => {
      urls.push(String(input));
      const body = JSON.parse(String(init?.body)) as {
        response_format: unknown;
      };
      formats.push(body.response_format);
      return Response.json({ choices: [{ message: { content: '{}' } }] });
    },
  );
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
  t.mock.method(globalThis, 'fetch', async (input: URL | RequestInfo) => {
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
