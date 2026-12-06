export interface RecommendationSummary {
  /** Raison principale, reprise telle quelle de la justification. */
  lead: string;
  /** Réserve principale, reprise telle quelle des limites ; null si les limites sont vides. */
  reserve: string | null;
  /** Réserves qui doivent rester visibles : données simulées. */
  simulated: string | null;
}

const capitalize = (text: string) =>
  text.charAt(0).toLocaleUpperCase('fr-FR') + text.slice(1);

/** Découpe en phrases entières, sans jamais couper une phrase. */
export function sentences(text: string): string[] {
  return text
    .split(/(?<=[.!?])\s+(?=[A-ZÀ-ÝÉ«])/)
    .map((s) => s.trim())
    .filter(Boolean);
}

/**
 * Synthèse courte construite uniquement à partir des textes déjà validés :
 * la raison qui suit les preuves dans la justification, et une phrase des limites.
 */
export function summarizeRecommendation(answer: {
  justification: string;
  limites: string;
}): RecommendationSummary {
  const reason = /\) ; (?!et «)(.+)$/s.exec(answer.justification);
  const verdict = /^Je recommande (\S+) parce que/.exec(answer.justification);
  const cited = [
    ...answer.justification.matchAll(
      /«([^»]+)»\s—\s(.+?)(?= \((?:chiffre|repère))/g,
    ),
  ].map((m) => `«${m[1]}» (${m[2]})`);
  const lead =
    reason && verdict && cited.length > 0
      ? `Passerelle recommande ${verdict[1]} : la fiche rapporte ${cited.join(' et ')}. ${capitalize(
          reason[1]
            .trim()
            .replace(
              /^ce repère doit être confirmé/i,
              'ces éléments doivent être confirmés',
            ),
        )}`
      : (sentences(answer.justification)[0] ?? answer.justification).replace(
          /^Je recommande /,
          'Passerelle recommande ',
        );
  const all = sentences(answer.limites);
  const simulated = all.find((s) => /simulée/i.test(s)) ?? null;
  const others = all.filter((s) => s !== simulated);
  const reserve =
    others.find((s) => /récit/i.test(s)) ??
    others.find((s) => /chiffre/i.test(s)) ??
    others[0] ??
    null;
  return { lead, reserve, simulated };
}
