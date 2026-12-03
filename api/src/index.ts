import express from 'express';
import pg from 'pg';
import { readFileSync } from 'node:fs';
import { extname } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  applyVerdictRule,
  askStructured,
  fallbackBrief,
  fallbackVerdict,
  ficheFor,
  prompts,
  trendsById,
  validateBrief,
  validateVerdict,
  type BriefResponse,
  type Trend,
  type TrendResponse,
} from './ai.js';
import { identity, loadCache, type Operation } from './aiCache.js';
import { ErreurReleve, jetonValide, lireEnvoi } from './collecte.js';

try {
  process.loadEnvFile();
} catch (error) {
  if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error;
}

const {
  DATABASE_URL,
  AI_BASE_URL,
  AI_MODEL,
  AI_API_KEY = '',
  COLLECTE_TOKEN = '',
} = process.env;
if (!DATABASE_URL) throw new Error('DATABASE_URL est obligatoire');
const PORT = Number(process.env.PORT ?? 3000);
const demoMode = process.env.AI_DEMO_MODE === 'true';
const cacheEntries = demoMode ? loadCache().entries : [];
const db = new pg.Pool({ connectionString: DATABASE_URL });
const app = express();
app.use(express.json({ limit: '1mb' }));

const schemas = ['001-schema.sql', '003-journal.sql', '004-collecte.sql'].map(
  (name) =>
    readFileSync(
      fileURLToPath(new URL(`../../db/init/${name}`, import.meta.url)),
      'utf8',
    ),
);
async function initializeDatabase() {
  for (const schema of schemas) await db.query(schema);
}

const verdicts: string[] = ['Suivre', 'Observer', 'Ignorer'];
const sourceStatuses: string[] = ['verifiee', 'a-confirmer'];
const liveCache = new Map<string, TrendResponse | BriefResponse>();

function cachedResponse(trend: Trend, operation: Operation) {
  const entries = cacheEntries
    .filter((entry) => {
      if (entry.trendId !== trend.id || entry.operation !== operation)
        return false;
      if (
        process.env.AI_CACHE_MODEL &&
        entry.model !== process.env.AI_CACHE_MODEL
      )
        return false;
      if (
        process.env.AI_CACHE_PROVIDER &&
        entry.provider !== process.env.AI_CACHE_PROVIDER
      )
        return false;
      const expected = identity(trend, operation, entry.provider, entry.model);
      return (
        entry.id === expected.id &&
        entry.ficheHash === expected.ficheHash &&
        entry.promptHash === expected.promptHash
      );
    })
    .sort((a, b) => b.generatedAt.localeCompare(a.generatedAt));
  for (const entry of entries) {
    try {
      const metadata = {
        source: 'cache' as const,
        model: entry.model,
        generatedAt: entry.generatedAt,
      };
      return operation === 'verdict'
        ? {
            ...applyVerdictRule(validateVerdict(entry.result, trend), trend),
            ...metadata,
          }
        : { brief: validateBrief(entry.result, trend), ...metadata };
    } catch (error) {
      console.warn(`[cache] ${entry.trendId}/${operation} invalide :`, error);
    }
  }
  return null;
}

function cacheMissMessage(operation: Operation): string {
  const available = [...trendsById.values()]
    .filter((trend) => cachedResponse(trend, operation))
    .map((trend) => trend.name);
  return `Aucune réponse pré-calculée pour cette tendance. Tendances disponibles pour ${operation === 'verdict' ? 'le verdict' : 'le brief'} : ${available.length ? available.join(', ') : 'aucune'}.`;
}

app.get('/api/health', async (_req, res) => {
  const { rows } = await db.query('SELECT version()');
  res.json({ status: 'ok', db: rows[0].version });
});

app.get('/api/questions', async (_req, res) => {
  const { rows } = await db.query(
    'SELECT * FROM questions ORDER BY id DESC LIMIT 10',
  );
  res.json(rows);
});

app.post('/api/questions', async (req, res) => {
  const question = String(req.body?.question ?? '').trim();
  if (!question) {
    res.status(400).json({ error: 'Question manquante' });
    return;
  }
  if (!AI_BASE_URL || !AI_MODEL)
    throw new Error('Fournisseur IA non configuré');
  const response = await fetch(`${AI_BASE_URL}/chat/completions`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(AI_API_KEY ? { Authorization: `Bearer ${AI_API_KEY}` } : {}),
    },
    signal: AbortSignal.timeout(20_000),
    body: JSON.stringify({
      model: AI_MODEL,
      messages: [{ role: 'user', content: question }],
    }),
  });
  if (!response.ok) throw new Error(`IA : ${response.status}`);
  const data = await response.json();
  const answer = data.choices[0].message.content;
  const { rows } = await db.query(
    'INSERT INTO questions (question, answer) VALUES ($1, $2) RETURNING *',
    [question, answer],
  );
  res.status(201).json(rows[0]);
});

app.get('/api/journal', async (_req, res) => {
  const [decisionRows, sourceRows] = await Promise.all([
    db.query('SELECT trend_id, verdict, decided_at FROM journal_decisions'),
    db.query('SELECT trend_id, source_index, status FROM journal_sources'),
  ]);
  const decisions: Record<string, { verdict: string; at: string }> = {};
  for (const row of decisionRows.rows) {
    if (!trendsById.has(row.trend_id)) continue;
    decisions[row.trend_id] = {
      verdict: row.verdict,
      at: row.decided_at.toISOString(),
    };
  }
  const sources: Record<string, (string | null)[]> = {};
  for (const row of sourceRows.rows) {
    const trend = trendsById.get(row.trend_id);
    if (!trend || row.source_index >= trend.sources.length) continue;
    sources[row.trend_id] ??= trend.sources.map(() => null);
    sources[row.trend_id][row.source_index] = row.status;
  }
  res.json({ decisions, sources });
});

app.put('/api/journal/decisions/:id', async (req, res) => {
  const trend = trendsById.get(req.params.id);
  if (!trend) {
    res.status(404).json({ erreur: 'Tendance inconnue' });
    return;
  }
  const verdict: unknown = req.body?.verdict;
  if (typeof verdict !== 'string' || !verdicts.includes(verdict)) {
    res.status(400).json({ erreur: 'Décision invalide' });
    return;
  }
  const { rows } = await db.query(
    `INSERT INTO journal_decisions (trend_id, verdict) VALUES ($1, $2)
     ON CONFLICT (trend_id)
     DO UPDATE SET verdict = EXCLUDED.verdict, decided_at = now()
     RETURNING verdict, decided_at`,
    [trend.id, verdict],
  );
  res.json({ verdict: rows[0].verdict, at: rows[0].decided_at.toISOString() });
});

app.put('/api/journal/sources/:id/:index', async (req, res) => {
  const trend = trendsById.get(req.params.id);
  const index = Number(req.params.index);
  if (
    !trend ||
    !Number.isInteger(index) ||
    index < 0 ||
    index >= trend.sources.length
  ) {
    res.status(404).json({ erreur: 'Source inconnue' });
    return;
  }
  const status: unknown = req.body?.status;
  if (
    status !== null &&
    (typeof status !== 'string' || !sourceStatuses.includes(status))
  ) {
    res.status(400).json({ erreur: 'Statut invalide' });
    return;
  }
  if (status === null) {
    await db.query(
      'DELETE FROM journal_sources WHERE trend_id = $1 AND source_index = $2',
      [trend.id, index],
    );
  } else {
    await db.query(
      `INSERT INTO journal_sources (trend_id, source_index, status)
       VALUES ($1, $2, $3)
       ON CONFLICT (trend_id, source_index)
       DO UPDATE SET status = EXCLUDED.status`,
      [trend.id, index, status],
    );
  }
  res.json({ status });
});

app.post(['/api/verdict', '/api/brief'], async (req, res) => {
  const operation: Operation =
    req.path === '/api/verdict' ? 'verdict' : 'brief';
  const id = typeof req.body?.id === 'string' ? req.body.id : '';
  const trend = trendsById.get(id);
  if (!trend) {
    res.status(404).json({ erreur: 'Tendance inconnue' });
    return;
  }
  if (demoMode) {
    const cached = cachedResponse(trend, operation);
    if (cached) {
      res.json(cached);
    } else {
      const message = cacheMissMessage(operation);
      res.json(
        operation === 'verdict'
          ? { ...fallbackVerdict(trend), message }
          : { brief: fallbackBrief(trend), source: 'secours', message },
      );
    }
    return;
  }
  const key = `${operation}:${trend.id}`;
  const previous = liveCache.get(key);
  if (previous) {
    res.json(previous);
    return;
  }
  try {
    const raw = await askStructured(prompts[operation], ficheFor(trend));
    const result: TrendResponse | BriefResponse =
      operation === 'verdict'
        ? {
            ...applyVerdictRule(validateVerdict(raw, trend), trend),
            source: 'ia',
            model: AI_MODEL,
          }
        : { brief: validateBrief(raw, trend), source: 'ia', model: AI_MODEL };
    liveCache.set(key, result);
    res.json(result);
  } catch (error) {
    console.warn(`[${operation}] ${trend.id} : réponse de secours`, error);
    res.json(
      operation === 'verdict'
        ? fallbackVerdict(trend)
        : { brief: fallbackBrief(trend), source: 'secours' },
    );
  }
});

app.post('/api/collecte', async (req, res) => {
  if (!COLLECTE_TOKEN) {
    res.status(503).json({ erreur: 'Collecte désactivée sur ce serveur' });
    return;
  }
  if (!jetonValide(req.get('authorization'), COLLECTE_TOKEN)) {
    res.status(401).json({ erreur: 'Jeton de collecte invalide' });
    return;
  }
  let envoi: ReturnType<typeof lireEnvoi>;
  try {
    envoi = lireEnvoi(req.body);
  } catch (error) {
    if (!(error instanceof ErreurReleve)) throw error;
    res.status(400).json({ erreur: error.message });
    return;
  }
  const client = await db.connect();
  try {
    await client.query('BEGIN');
    for (const { terme, tendance } of envoi.termes) {
      await client.query(
        `INSERT INTO collecte_termes (terme, trend_id) VALUES ($1, $2)
         ON CONFLICT (terme)
         DO UPDATE SET trend_id = EXCLUDED.trend_id, updated_at = now()`,
        [terme, tendance && trendsById.has(tendance) ? tendance : null],
      );
    }
    for (const r of envoi.releves) {
      await client.query(
        `INSERT INTO collecte_releves (terme, plateforme, collected_at, contenu)
         VALUES ($1, $2, $3, $4)
         ON CONFLICT (terme, plateforme, collected_at)
         DO UPDATE SET contenu = EXCLUDED.contenu, received_at = now()`,
        [
          r.terme,
          r.plateforme,
          r.collecteLe,
          JSON.stringify({
            indicateurs: r.indicateurs,
            liens: r.liens,
            associes: r.associes,
          }),
        ],
      );
    }
    await client.query('COMMIT');
  } catch (error) {
    await client.query('ROLLBACK');
    throw error;
  } finally {
    client.release();
  }
  res.status(201).json({
    termes: envoi.termes.length,
    releves: envoi.releves.length,
  });
});

app.get('/api/collecte', async (req, res) => {
  const tendance =
    typeof req.query.tendance === 'string' ? req.query.tendance : null;
  const { rows } = await db.query(
    `SELECT DISTINCT ON (r.terme, r.plateforme)
            r.terme, t.trend_id, r.plateforme, r.collected_at, r.contenu,
            count(*) OVER (PARTITION BY r.terme, r.plateforme) AS nombre
       FROM collecte_releves r
       LEFT JOIN collecte_termes t ON t.terme = r.terme
      WHERE $1::text IS NULL OR t.trend_id = $1
      ORDER BY r.terme, r.plateforme, r.collected_at DESC`,
    [tendance],
  );
  const termes = new Map<
    string,
    { terme: string; tendance: string | null; releves: unknown[] }
  >();
  for (const row of rows) {
    let entry = termes.get(row.terme);
    if (!entry) {
      entry = { terme: row.terme, tendance: row.trend_id, releves: [] };
      termes.set(row.terme, entry);
    }
    entry.releves.push({
      plateforme: row.plateforme,
      collecteLe: row.collected_at.toISOString(),
      nombreReleves: Number(row.nombre),
      ...row.contenu,
    });
  }
  res.json({ termes: [...termes.values()] });
});

app.use('/api', (_req, res) => {
  res.status(404).json({ erreur: 'Route API inconnue' });
});

const webDist = fileURLToPath(new URL('../../web/dist/', import.meta.url));
app.use(express.static(webDist));
app.use((req, res, next) => {
  if (req.method !== 'GET' || !req.accepts('html') || extname(req.path)) {
    next();
    return;
  }
  res.sendFile('index.html', { root: webDist });
});

initializeDatabase()
  .then(() =>
    app.listen(PORT, '0.0.0.0', () =>
      console.log(`API sur http://0.0.0.0:${PORT}`),
    ),
  )
  .catch((error: unknown) => {
    console.error('[base] initialisation impossible :', error);
    process.exitCode = 1;
    void db.end();
  });
