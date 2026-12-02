import { renameSync, rmSync, writeFileSync } from 'node:fs';
import { parseArgs } from 'node:util';
import {
  applyVerdictRule,
  askStructured,
  contextFor,
  prompts,
  renderBriefSelection,
  renderVerdictSelection,
  schemaFor,
  trendsById,
} from './ai.js';
import {
  CACHE_PATH,
  cacheTimeout,
  checkModelAvailable,
  identity,
  loadCache,
  providerOf,
  type Operation,
} from './aiCache.js';

const {
  AI_BASE_URL,
  AI_MODEL,
  AI_API_KEY = '',
  AI_CACHE_TIMEOUT_MS,
} = process.env;
if (!AI_BASE_URL || !AI_MODEL) {
  throw new Error('Configurer AI_BASE_URL et AI_MODEL pour générer le cache.');
}

const provider = providerOf(AI_BASE_URL);
const timeoutMs = cacheTimeout(AI_CACHE_TIMEOUT_MS);
const { values, positionals: ids } = parseArgs({
  allowPositionals: true,
  options: { operation: { type: 'string' } },
});
if (
  values.operation !== undefined &&
  values.operation !== 'verdict' &&
  values.operation !== 'brief'
) {
  throw new Error('L’opération doit être « verdict » ou « brief ».');
}
const operations: Operation[] = values.operation
  ? [values.operation]
  : ['verdict', 'brief'];
const requested = ids.length
  ? ids
  : ['chocolat-dubai-pistache', 'matcha', 'yuzu'];
let cache = loadCache();
let failures = 0;

await checkModelAvailable(AI_BASE_URL, AI_MODEL, AI_API_KEY);
console.log(
  `Fournisseur ${provider} accessible ; modèle ${AI_MODEL} disponible.`,
);

for (const id of requested) {
  const trend = trendsById.get(id);
  if (!trend) {
    console.error(`Tendance inconnue : ${id}`);
    failures++;
    continue;
  }
  for (const operation of operations) {
    try {
      if (!trend.sources.some((source) => source.label === 'Fait')) {
        throw new Error('Aucune source Fait pour étayer une réponse IA');
      }
      const raw = await askStructured(
        prompts[operation],
        contextFor(trend, operation),
        timeoutMs,
        schemaFor(operation, trend),
      );
      const result =
        operation === 'verdict'
          ? applyVerdictRule(renderVerdictSelection(raw, trend), trend)
          : renderBriefSelection(raw, trend);
      const key = identity(trend, operation, provider, AI_MODEL);
      const current = loadCache();
      const next = {
        ...current,
        entries: [
          ...current.entries.filter((entry) => entry.id !== key.id),
          { ...key, generatedAt: new Date().toISOString(), result },
        ],
      };
      const temporaryPath = `${CACHE_PATH}.${process.pid}.tmp`;
      try {
        writeFileSync(temporaryPath, `${JSON.stringify(next, null, 2)}\n`);
        renameSync(temporaryPath, CACHE_PATH);
      } finally {
        rmSync(temporaryPath, { force: true });
      }
      cache = next;
      console.log(`${id} / ${operation} : réponse validée et enregistrée`);
    } catch (error) {
      failures++;
      console.error(
        `${id} / ${operation} : génération échouée (${error instanceof Error ? error.message : String(error)})`,
      );
    }
  }
}

console.log(`${cache.entries.length} entrée(s) au total dans le cache.`);
if (failures) {
  console.error(
    `${failures} génération(s) échouée(s), aucun secours enregistré.`,
  );
  process.exitCode = 1;
}
