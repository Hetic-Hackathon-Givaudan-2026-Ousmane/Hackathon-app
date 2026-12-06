export type SourceType = 'social' | 'search' | 'press' | 'perfume';
export type SourceLabel = 'Fait' | 'Récit';
export type Stage = 'faible' | 'hausse' | 'pic' | 'retombee';
export type Verdict = 'Suivre' | 'Observer' | 'Ignorer';
export type Lane = 'gout' | 'parfum';
/** Fiabilité d'un point de la frise : un fait sourcé, un récit, ou un repère sans source. */
export type Reliability = 'fait' | 'recit' | 'a-confirmer';

export interface Source {
  type: SourceType;
  label: SourceLabel;
  /** AAAA-MM ou AAAA-MM-JJ ; null si la date reste à confirmer */
  date: string | null;
  /** Ce que dit la source, en une ligne */
  excerpt: string;
  /** Publication et date de publication, telles que fournies */
  outlet: string;
  /** Résumé à relire par l'analyste */
  summary: string;
  /** Chiffre clé de la source (ex. "+1 234 %"), absent ou null si la fiche n'en fournit pas */
  keyFigure?: string | null;
  /** Vide si aucune URL n'a été fournie : aucun lien n'est alors affiché */
  url: string;
}

export interface TimelineEvent {
  lane: Lane;
  /** Libellé de date affiché (ex. "Déc. 2023"), ou null si à confirmer */
  when: string | null;
  text: string;
  reliability: Reliability;
  /** Date structurée AAAA-MM ; sert au tri et au calcul du délai. Absente si la date est inconnue. */
  date?: string | null;
  /** Antécédent : événement antérieur au point de départ, qui n'établit aucun passage du goût au parfum. */
  antecedent?: boolean;
  /** Borne du délai historique : départ côté goût, arrivée côté parfum. */
  delayBound?: 'depart' | 'arrivee';
  /** Référence précise de l'événement ; vide ou absente si l'article exact reste à renseigner. */
  reference?: { outlet: string; date: string | null; url: string };
  /** Précaution de lecture (précision au mois, source unique, divergence de date). */
  caution?: string;
}

/** Stade d'un univers ; `stage` vaut null quand aucune trace datée n'est documentée. */
export interface UniverseStage {
  stage: Stage | null;
  label: string;
}

export const NO_TRACE_LABEL = 'Aucune trace documentée';

export interface Signal {
  id: string;
  name: string;
  hook: string;
  family: string;
  /** Note goût présentée sur le stand */
  ingredient: string;
  /** Stade du goût (alimentaire) ; conservé pour les fiches sans `goutStage`. */
  stage: Stage;
  /** Stade du goût avec son libellé daté ; absent sur les fiches anciennes. */
  goutStage?: UniverseStage;
  /** Stade du parfum ; absent sur les fiches anciennes. */
  parfumStage?: UniverseStage;
  verdict: Verdict;
  sources: Source[];
  events: TimelineEvent[];
  /** 0 à 1 : longueur de la file */
  signalIntensity: number;
  /** -1 à 1 : arrivées contre départs */
  flow: number;
  /** Texte du délai goût vers parfum, ou null tant qu'il n'est pas prouvé */
  gustoToPerfumeDelay: string | null;
  isSimulated: boolean;
  /** Textes de secours relus, utilisés si l'IA est indisponible */
  fallback: {
    justification: string;
    limites: string;
    brief?: { pourquoi: string; fenetre: string; reserve: string };
  };
}

export const SOURCE_TYPE_LABEL: Record<SourceType, string> = {
  social: 'Réseaux sociaux',
  search: 'Recherches en ligne',
  press: 'Presse et ventes',
  perfume: 'Lien avec le parfum',
};

export const STAGE_LABEL: Record<Stage, string> = {
  faible: 'Signal faible',
  hausse: 'En hausse',
  pic: 'Pic',
  retombee: 'Retombée',
};

/** Stades goût et parfum d'une fiche, avec repli pour les fiches sans les nouveaux champs. */
export function universeStages(
  s: Pick<Signal, 'stage' | 'goutStage' | 'parfumStage'>,
): {
  gout: UniverseStage;
  parfum: UniverseStage;
} {
  return {
    gout: s.goutStage ?? { stage: s.stage, label: STAGE_LABEL[s.stage] },
    parfum: s.parfumStage ?? { stage: null, label: NO_TRACE_LABEL },
  };
}

export const STAGE_ORDER: Stage[] = ['faible', 'hausse', 'pic', 'retombee'];

/** Les trois types qui fondent un verdict : réseaux sociaux, recherches, presse et ventes. */
export const CORE_TYPES: SourceType[] = ['social', 'search', 'press'];

export const NO_FIGURE_LABEL = 'Chiffre non disponible';
export const NO_LINK_LABEL = 'Lien de l’article à renseigner';
export const NO_DATE_LABEL = 'Date non renseignée';

export function keyFigureText(s: Pick<Source, 'keyFigure'>): string {
  return s.keyFigure?.trim() || NO_FIGURE_LABEL;
}

/** URL de l'article exact : une page d'accueil ou une URL invalide n'est pas un lien d'article. */
export function articleUrl(s: Pick<Source, 'url'>): string | null {
  try {
    const u = new URL(s.url);
    const isHttp = u.protocol === 'https:' || u.protocol === 'http:';
    const isHome = u.pathname.replace(/\/+$/, '') === '' && !u.search;
    return isHttp && !isHome ? u.href : null;
  } catch {
    return null;
  }
}

/** Libellé de pastille : "Récit de presse" pour la presse, "Récit" ailleurs. */
export function labelText(s: Pick<Source, 'label' | 'type'>): string {
  if (s.label === 'Fait') return 'Fait';
  return s.type === 'press' || s.type === 'perfume'
    ? 'Récit de presse'
    : 'Récit';
}

export type VerificationStatus = 'verifiee' | 'a-confirmer' | null;

/** Un récit de presse n'est jamais compté comme vérifié, même si l'analyste l'a coché. */
export function countsAsVerified(
  s: Pick<Source, 'label' | 'type'>,
  status: VerificationStatus,
): boolean {
  return status === 'verifiee' && labelText(s) !== 'Récit de presse';
}

export function verifiedCount(
  sources: Pick<Source, 'label' | 'type'>[],
  statuses: VerificationStatus[],
): number {
  return sources.filter((s, i) => countsAsVerified(s, statuses[i] ?? null))
    .length;
}

export function sourceTypeCount(s: Pick<Signal, 'sources'>): number {
  return new Set(
    s.sources.map((x) => x.type).filter((t) => CORE_TYPES.includes(t)),
  ).size;
}

/* Contrats de l'API IA, partagés entre le navigateur et le serveur. */
export type AnswerSource = 'ia' | 'cache' | 'secours';

export interface VerdictAnswer {
  verdict: Verdict;
  justification: string;
  limites: string;
}

export interface VerdictResponse extends VerdictAnswer {
  source: AnswerSource;
  model?: string;
  generatedAt?: string;
  message?: string;
}

export interface Brief {
  pourquoi: string;
  fenetre: string;
  reserve: string;
}

export interface BriefResponse {
  brief: Brief;
  source: AnswerSource;
  model?: string;
  generatedAt?: string;
  message?: string;
}

export const NO_DELAY_LABEL = 'Délai non documenté';

export interface HistoricalDelay {
  months: number;
  from: TimelineEvent;
  to: TimelineEvent;
}

const MONTH_PATTERN = /^(\d{4})-(\d{2})/;

/** Nombre de mois entre deux dates AAAA-MM (ou AAAA-MM-JJ) ; null si une date manque ou est invalide. */
export function monthsBetween(
  from: string | null | undefined,
  to: string | null | undefined,
): number | null {
  const a = from ? MONTH_PATTERN.exec(from) : null;
  const b = to ? MONTH_PATTERN.exec(to) : null;
  if (!a || !b) return null;
  return (Number(b[1]) - Number(a[1])) * 12 + (Number(b[2]) - Number(a[2]));
}

const SEASONS: Record<string, [number, number]> = {
  printemps: [3, 5],
  ete: [6, 8],
  automne: [9, 11],
  hiver: [12, 14],
};

/**
 * Période approximative lue dans un libellé saisonnier (« Automne 2024 »), en mois AAAA-MM.
 * Saisons météorologiques ; l'hiver commence en décembre de l'année indiquée.
 * Sert uniquement à ordonner la frise : jamais de borne de calcul.
 */
export function approximatePeriod(
  when: string | null | undefined,
): { start: string; end: string } | null {
  const m = when
    ? /^(printemps|[eé]t[eé]|automne|hiver)\s+(\d{4})$/i.exec(when.trim())
    : null;
  if (!m) return null;
  const name = m[1].toLowerCase().replace(/[éÉ]/g, 'e');
  const [from, to] = SEASONS[name];
  const year = Number(m[2]);
  const fmt = (month: number) =>
    month > 12
      ? `${year + 1}-${String(month - 12).padStart(2, '0')}`
      : `${year}-${String(month).padStart(2, '0')}`;
  return { start: fmt(from), end: fmt(to) };
}

/** Clé de tri : date structurée, sinon début de la période approximative, sinon null. */
function sortKey(event: {
  date?: string | null;
  when?: string | null;
}): string | null {
  return event.date ?? approximatePeriod(event.when)?.start ?? null;
}

/** Événements triés par date structurée ou période approximative ; les autres restent à la fin, dans leur ordre d'origine. */
export function chronological<
  T extends { date?: string | null; when?: string | null },
>(events: T[]): T[] {
  return events
    .map((event, index) => ({ event, index }))
    .sort((x, y) => {
      const a = sortKey(x.event);
      const b = sortKey(y.event);
      if (a === null || b === null) {
        return Number(a === null) - Number(b === null) || x.index - y.index;
      }
      return a.localeCompare(b) || x.index - y.index;
    })
    .map(({ event }) => event);
}

/**
 * Délai historique entre les deux bornes documentées (départ goût, arrivée parfum),
 * calculé à partir des dates structurées. Les antécédents ne comptent jamais.
 * Retourne null si une borne manque, n'est pas datée ou si l'ordre est inversé.
 */
export function historicalDelay(signal: {
  events: TimelineEvent[];
}): HistoricalDelay | null {
  const usable = signal.events.filter((e) => !e.antecedent && e.date);
  const from = chronological(
    usable.filter((e) => e.lane === 'gout' && e.delayBound === 'depart'),
  )[0];
  const to = chronological(
    usable.filter((e) => e.lane === 'parfum' && e.delayBound === 'arrivee'),
  )[0];
  if (!from || !to) return null;
  const months = monthsBetween(from.date, to.date);
  return months !== null && months >= 0 ? { months, from, to } : null;
}

export function delayLabel(signal: { events: TimelineEvent[] }): string {
  const delay = historicalDelay(signal);
  return delay
    ? `Environ ${delay.months} mois, observé sur ce cas`
    : NO_DELAY_LABEL;
}
