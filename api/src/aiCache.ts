import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import {
  contextFor,
  ficheFor,
  isRecord,
  prompts,
  RENDERING_VERSION,
  schemaFor,
  USER_PROMPT_PREFIX,
  type Trend,
} from './ai.js';

export type Operation = 'verdict' | 'brief';

export type CacheEntry = {
  id: string;
  trendId: string;
  operation: Operation;
  provider: string;
  model: string;
  ficheHash: string;
  promptHash: string;
  generatedAt: string;
  result: unknown;
};

export type CacheFile = { version: 1; entries: CacheEntry[] };

export const CACHE_PATH = fileURLToPath(
  new URL('../../web/src/passerelle/data/ai-cache.json', import.meta.url),
);

export function sha256(text: string): string {
  return createHash('sha256').update(text).digest('hex');
}

export function providerOf(baseUrl: string): string {
  return new URL(baseUrl).host;
}

export function cacheTimeout(value: string | undefined): number {
  if (value === undefined) return 180_000;
  const timeout = Number(value);
  if (
    !/^\d+$/.test(value) ||
    !Number.isSafeInteger(timeout) ||
    timeout < 1 ||
    timeout > 4_294_967_295
  ) {
    throw new Error(
      'AI_CACHE_TIMEOUT_MS doit être un entier entre 1 et 4294967295 millisecondes.',
    );
  }
  return timeout;
}

export async function checkModelAvailable(
  baseUrl: string,
  model: string,
  apiKey: string,
): Promise<void> {
  const provider = providerOf(baseUrl);
  let response: Response;
  try {
    response = await fetch(`${baseUrl.replace(/\/+$/, '')}/models`, {
      headers: apiKey ? { Authorization: `Bearer ${apiKey}` } : {},
      signal: AbortSignal.timeout(20_000),
    });
  } catch (error) {
    throw new Error(
      `Fournisseur IA ${provider} inaccessible : vérifiez qu'Ollama est démarré et que AI_BASE_URL est correct.`,
      { cause: error },
    );
  }
  if (!response.ok) {
    throw new Error(
      `Impossible de vérifier les modèles sur ${provider} : HTTP ${response.status}.`,
    );
  }
  const body: unknown = await response.json();
  if (
    !isRecord(body) ||
    !Array.isArray(body.data) ||
    !body.data.every((item) => isRecord(item) && typeof item.id === 'string')
  ) {
    throw new Error(`Liste de modèles invalide renvoyée par ${provider}.`);
  }
  if (!body.data.some((item) => item.id === model)) {
    throw new Error(
      `Modèle ${model} absent de ${provider} : pour Ollama, exécutez « ollama pull ${model} ».`,
    );
  }
}

export function identity(
  trend: Trend,
  operation: Operation,
  provider: string,
  model: string,
) {
  const ficheHash = sha256(
    JSON.stringify([ficheFor(trend), contextFor(trend, operation)]),
  );
  const promptHash = sha256(
    JSON.stringify([
      prompts[operation],
      USER_PROMPT_PREFIX,
      schemaFor(operation, trend),
      RENDERING_VERSION,
    ]),
  );
  const id = sha256(
    JSON.stringify([
      trend.id,
      operation,
      provider,
      model,
      ficheHash,
      promptHash,
    ]),
  );
  return {
    id,
    trendId: trend.id,
    operation,
    provider,
    model,
    ficheHash,
    promptHash,
  };
}

function isEntry(value: unknown): value is CacheEntry {
  if (typeof value !== 'object' || value === null) return false;
  const e = value as Record<string, unknown>;
  return (
    typeof e.id === 'string' &&
    /^[a-f0-9]{64}$/.test(e.id) &&
    typeof e.trendId === 'string' &&
    e.trendId.length > 0 &&
    (e.operation === 'verdict' || e.operation === 'brief') &&
    typeof e.provider === 'string' &&
    e.provider.length > 0 &&
    typeof e.model === 'string' &&
    e.model.length > 0 &&
    typeof e.ficheHash === 'string' &&
    /^[a-f0-9]{64}$/.test(e.ficheHash) &&
    typeof e.promptHash === 'string' &&
    /^[a-f0-9]{64}$/.test(e.promptHash) &&
    typeof e.generatedAt === 'string' &&
    !Number.isNaN(Date.parse(e.generatedAt)) &&
    'result' in e
  );
}

export function parseCache(raw: unknown): CacheFile {
  if (
    typeof raw !== 'object' ||
    raw === null ||
    (raw as { version?: unknown }).version !== 1 ||
    !Array.isArray((raw as { entries?: unknown }).entries) ||
    !(raw as { entries: unknown[] }).entries.every(isEntry)
  ) {
    throw new Error(
      'Cache IA invalide : attendu { version: 1, entries: [...] }',
    );
  }
  return raw as CacheFile;
}

export function loadCache(path = CACHE_PATH): CacheFile {
  return parseCache(JSON.parse(readFileSync(path, 'utf8')));
}
