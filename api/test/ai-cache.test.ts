import {
  approximatePeriod,
  articleUrl,
  chronological,
  delayLabel,
  historicalDelay,
  keyFigureText,
  monthsBetween,
  NO_LINK_LABEL,
  verifiedCount,
  type VerificationStatus,
} from '../../web/src/passerelle/data/types.ts';
import {
  sentences,
  summarizeRecommendation,
} from '../../web/src/passerelle/lib/summary.ts';
import assert from 'node:assert/strict';
import test from 'node:test';
import {
  applyVerdictRule,
  delayLabel as apiDelayLabel,
  historicalDelay as apiHistoricalDelay,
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
  const dubai = trendsById.get('chocolat-dubai-pistache');
  if (!dubai) throw new Error('Fiche chocolat absente');
  const chocolate = {
    ...dubai,
    events: dubai.events.map((event) => ({ ...event, delayBound: undefined })),
  };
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
  const dubai = trendsById.get('chocolat-dubai-pistache');
  if (!dubai) throw new Error('Fiche chocolat absente');
  // Sans bornes documentées : le délai reste non documenté.
  const chocolate = {
    ...dubai,
    events: dubai.events.map((event) => ({ ...event, delayBound: undefined })),
  };
  const verdictSchema = schemaFor('verdict', chocolate);
  assert.deepEqual(verdictSchema.properties.sourceIndexes, {
    type: 'array',
    items: { type: 'integer', enum: [2, 1, 0] },
    minItems: 1,
    maxItems: 2,
    uniqueItems: true,
  });
  const verdict = renderVerdictSelection(
    { verdict: 'Observer', sourceIndexes: [1] },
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
      renderVerdictSelection(
        { verdict: 'Suivre', sourceIndexes: [3] },
        chocolate,
      ),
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
    { verdict: 'Observer', sourceIndexes: [0] },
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

test('Suivre ramené à Observer : le texte annonce Observer et la restriction', () => {
  const chocolate = trendsById.get('chocolat-dubai-pistache');
  if (!chocolate) throw new Error('Fiche chocolat absente');
  const suivre = renderVerdictSelection(
    { verdict: 'Suivre', sourceIndexes: [1] },
    chocolate,
  );
  assert.match(suivre.justification, /^Je recommande Suivre/);

  const final = applyVerdictRule(suivre, chocolate);
  assert.equal(final.verdict, 'Observer');
  assert.match(final.justification, /^Je recommande Observer/);
  assert.doesNotMatch(final.justification, /Je recommande Suivre/);
  assert.doesNotMatch(final.justification, /mérite un suivi/);
  assert.match(final.justification, /Suivre n’est pas retenu/);
  assert.match(final.justification, /sans trace datée documentée/);

  const stub = { ...chocolate, verdict: 'Suivre' as const };
  const fallback = fallbackVerdict(stub);
  assert.equal(fallback.source, 'secours');
  assert.equal(fallback.verdict, 'Observer');
  assert.match(fallback.justification, /^Je recommande Observer/);

  const rising = {
    ...chocolate,
    stage: 'hausse',
    goutStage: { stage: 'hausse', label: 'En hausse' },
  };
  const kept = applyVerdictRule(
    renderVerdictSelection({ verdict: 'Suivre', sourceIndexes: [1] }, rising),
    rising,
  );
  assert.equal(kept.verdict, 'Suivre');
  assert.match(kept.justification, /suivi/);
  assert.match(kept.justification, /goût/);
  assert.match(kept.justification, /relais en parfumerie reste une hypothèse/);

  const peakWithPerfume = {
    ...chocolate,
    parfumStage: { stage: 'hausse', label: 'En hausse' },
  };
  assert.equal(applyVerdictRule(suivre, peakWithPerfume).verdict, 'Suivre');

  const fallen = {
    ...rising,
    goutStage: { stage: 'retombee', label: 'Retombée' },
  };
  assert.equal(applyVerdictRule(suivre, fallen).verdict, 'Observer');
  const fewSources = { ...rising, sources: rising.sources.slice(0, 2) };
  assert.equal(applyVerdictRule(suivre, fewSources).verdict, 'Observer');

  const ignore = { ...suivre, verdict: 'Ignorer' as const };
  assert.equal(applyVerdictRule(ignore, fallen), ignore);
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

test('verdict : deux chiffres distincts cités avec leur source, ou limite expliquée', () => {
  const chocolate = trendsById.get('chocolat-dubai-pistache');
  if (!chocolate) throw new Error('Fiche chocolat absente');
  const single = renderVerdictSelection(
    { verdict: 'Observer', sourceIndexes: [1] },
    chocolate,
  );
  assert.match(single.justification, /\+1 234 %/);
  assert.match(single.justification, /NielsenIQ/);
  assert.match(single.justification, /repère chronologique : 2025-03/);
  assert.match(single.justification, /chiffre non disponible/);
  assert.match(single.limites, /ne comporte qu’un seul chiffre sourcé/);

  const withSecondFigure = {
    ...chocolate,
    sources: chocolate.sources.map((source, index) =>
      index === 1 ? { ...source, keyFigure: '100' } : source,
    ),
  };
  const two = renderVerdictSelection(
    { verdict: 'Observer', sourceIndexes: [1] },
    withSecondFigure,
  );
  assert.match(two.justification, /chiffre clé : 100/);
  assert.match(two.justification, /chiffre clé : \+1 234 %/);
  assert.doesNotMatch(two.limites, /ne comporte/);

  const sameFigure = {
    ...chocolate,
    sources: chocolate.sources.map((source, index) =>
      index === 1 ? { ...source, keyFigure: '+1234 %' } : source,
    ),
  };
  const duplicated = renderVerdictSelection(
    { verdict: 'Observer', sourceIndexes: [1] },
    sameFigure,
  );
  assert.match(duplicated.limites, /qu’un seul chiffre sourcé/);

  assert.throws(
    () =>
      renderVerdictSelection(
        { verdict: 'Observer', sourceIndexes: [1, 1] },
        chocolate,
      ),
    /une ou deux sources/,
  );
  assert.throws(
    () =>
      renderVerdictSelection(
        { verdict: 'Observer', sourceIndexes: [] },
        chocolate,
      ),
    /une ou deux sources/,
  );
  assert.throws(
    () =>
      renderVerdictSelection(
        { verdict: 'Observer', sourceIndexes: [3] },
        chocolate,
      ),
    /non factuelle/,
  );
});

test('sources : lien d’article exact, chiffre et compteur de vérification', () => {
  assert.equal(articleUrl({ url: '' }), null);
  assert.equal(articleUrl({ url: 'https://gulfnews.com/' }), null);
  assert.equal(articleUrl({ url: 'pas une url' }), null);
  assert.equal(
    articleUrl({ url: 'https://gulfnews.com/business/article-1' }),
    'https://gulfnews.com/business/article-1',
  );
  assert.equal(keyFigureText({ keyFigure: null }), 'Chiffre non disponible');
  assert.equal(keyFigureText({ keyFigure: '+1 234 %' }), '+1 234 %');

  assert.equal(
    articleUrl({ url: 'https://example.com/' }),
    null,
    'une page d’accueil est refusée',
  );
  assert.equal(
    articleUrl({ url: 'https://example.com/2025/03/article' }),
    'https://example.com/2025/03/article',
    'un lien d’article est accepté',
  );
  assert.equal(NO_LINK_LABEL, 'Lien de l’article à renseigner');
  assert.equal(
    articleUrl({ url: '' }),
    null,
    'une URL absente n’est pas un lien',
  );

  const sources = [
    { label: 'Fait' as const, type: 'search' as const },
    { label: 'Fait' as const, type: 'press' as const },
    { label: 'Récit' as const, type: 'press' as const },
    { label: 'Récit' as const, type: 'perfume' as const },
    { label: 'Récit' as const, type: 'social' as const },
  ];
  const allVerified: VerificationStatus[] = sources.map(() => 'verifiee');
  assert.equal(verifiedCount(sources, allVerified), 3);
  assert.equal(
    verifiedCount(sources, [null, 'a-confirmer', null, null, null]),
    0,
  );
});

test('délai historique : décembre 2023 → février 2025, dates manquantes et ordre', () => {
  const dubai = trendsById.get('chocolat-dubai-pistache');
  if (!dubai) throw new Error('Fiche chocolat absente');
  assert.equal(monthsBetween('2023-12', '2025-02'), 14);
  assert.equal(monthsBetween('2023-12', null), null);
  assert.equal(monthsBetween('décembre', '2025-02'), null);
  assert.equal(apiHistoricalDelay(dubai)?.months, 14);
  assert.equal(historicalDelay(dubai)?.months, 14);
  assert.equal(delayLabel(dubai), 'Environ 14 mois, observé sur ce cas');
  assert.match(apiDelayLabel(dubai), /^Environ 14 mois, observé sur ce cas/);
  assert.match(apiDelayLabel(dubai), /ni prévision ni preuve de causalité/);

  const withoutDate = {
    ...dubai,
    events: dubai.events.map((e) =>
      e.delayBound === 'arrivee' ? { ...e, date: null } : e,
    ),
  };
  assert.equal(historicalDelay(withoutDate), null);
  assert.equal(delayLabel(withoutDate), 'Délai non documenté');
  assert.equal(apiHistoricalDelay(withoutDate), null);

  const kayaliOnly = {
    ...dubai,
    events: dubai.events.filter((e) => e.delayBound !== 'arrivee'),
  };
  assert.equal(delayLabel(kayaliOnly), 'Délai non documenté');
  const matcha = trendsById.get('matcha');
  if (!matcha) throw new Error('Fiche matcha absente');
  assert.equal(delayLabel(matcha), 'Délai non documenté');

  const reversed = {
    ...dubai,
    events: dubai.events.map((e) =>
      e.delayBound === 'depart' ? { ...e, date: '2025-06' } : e,
    ),
  };
  assert.equal(historicalDelay(reversed), null);

  const dates = chronological(dubai.events).map((e) => e.date ?? null);
  assert.deepEqual(dates, [
    '2023-03',
    '2023-12',
    null,
    '2025-02',
    '2025-03',
    '2025-03',
  ]);
  assert.equal(chronological(dubai.events).at(0)?.antecedent, true);
});

test('brief : référence historique ni prévision ni causalité, antécédent exclu du calcul', () => {
  const dubai = trendsById.get('chocolat-dubai-pistache');
  if (!dubai) throw new Error('Fiche chocolat absente');
  const brief = renderBriefSelection(
    {
      opportunite: 'tester_concept_gout',
      action: 'verifier_sources',
      sourceIndex: 1,
    },
    dubai,
  );
  assert.match(brief.fenetre, /environ 14 mois/);
  assert.doesNotMatch(brief.fenetre, /^À confirmer/);
  assert.match(brief.reserve, /intervalle historique/);
  assert.match(brief.reserve, /pas une prévision/);
  assert.match(brief.reserve, /causalité/);
  assert.throws(
    () =>
      validateBrief(
        { ...brief, reserve: brief.reserve.replace(/causalité/, 'lien') },
        dubai,
      ),
    /causalité/,
  );
  const kayaliAsDeparture = {
    ...dubai,
    events: dubai.events.map((e) =>
      e.antecedent ? { ...e, delayBound: 'arrivee' as const } : e,
    ),
  };
  assert.equal(apiHistoricalDelay(kayaliAsDeparture)?.months, 14);
});

test('synthèse de recommandation : phrases entières, réserve et simulation visibles', () => {
  const evidence =
    'Je recommande Observer parce que la fiche rapporte «A» — X (chiffre : 5 %) ; et «B» — Y (chiffre non disponible) ; ce repère doit être confirmé.';
  const limites =
    'La fiche ne comporte qu’un seul chiffre sourcé. Cette fiche est simulée et ne constitue pas une observation réelle. La mention «C» est un récit à confirmer.';
  const full = summarizeRecommendation({ justification: evidence, limites });
  assert.equal(
    full.lead,
    'Passerelle recommande Observer : la fiche rapporte «A» (X) et «B» (Y). Ces éléments doivent être confirmés.',
  );
  assert.ok(!full.lead.includes('Ce repère'));
  assert.match(full.reserve ?? '', /récit à confirmer\.$/);
  assert.match(full.simulated ?? '', /simulée/);

  const fallback = summarizeRecommendation({
    justification: 'Je recommande Observer car les données sont limitées.',
    limites: '',
  });
  assert.equal(
    fallback.lead,
    'Passerelle recommande Observer car les données sont limitées.',
  );
  assert.equal(fallback.reserve, null);

  for (const text of [full.lead, full.reserve ?? '', fallback.lead]) {
    assert.ok(!text.includes('…'));
    assert.ok(/[.!?]$/.test(text));
  }
  assert.deepEqual(sentences('Un. Deux ! Trois ?'), [
    'Un.',
    'Deux !',
    'Trois ?',
  ]);
});

test('frise : période approximative ordonnée sans servir de borne de calcul', () => {
  const dubai = trendsById.get('chocolat-dubai-pistache');
  if (!dubai) throw new Error('Fiche chocolat absente');
  assert.deepEqual(approximatePeriod('Automne 2024'), {
    start: '2024-09',
    end: '2024-11',
  });
  assert.deepEqual(approximatePeriod('Hiver 2024'), {
    start: '2024-12',
    end: '2025-02',
  });
  assert.equal(approximatePeriod('Bientôt'), null);
  assert.equal(approximatePeriod(null), null);

  const taste = chronological(dubai.events).filter((e) => e.lane === 'gout');
  assert.deepEqual(
    taste.map((e) => e.when),
    ['Déc. 2023', 'Automne 2024', 'Mars 2025'],
  );
  const autumn = taste[1];
  assert.equal(autumn.date ?? null, null);
  assert.equal(autumn.reliability, 'a-confirmer');

  const all = chronological(dubai.events).map((e) => e.when);
  assert.ok(all.indexOf('Mars 2023') < all.indexOf('Déc. 2023'));

  const withBounds = historicalDelay(dubai);
  assert.equal(withBounds?.months, 14);
  assert.equal(withBounds?.from.when, 'Déc. 2023');

  const noOther = chronological([
    { when: 'Automne 2024', date: null },
    { when: 'Date inconnue', date: null },
    { when: 'Août 2024', date: '2024-08' },
  ]).map((e) => e.when);
  assert.deepEqual(noOther, ['Août 2024', 'Automne 2024', 'Date inconnue']);
});
