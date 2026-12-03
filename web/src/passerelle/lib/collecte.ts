/* Relevés de la collecte réelle (tools/collecte), lus sur GET /api/collecte. */

export type Plateforme =
  | 'tiktok'
  | 'youtube'
  | 'google_trends'
  | 'pinterest'
  | 'reddit'
  | 'creative_center';

export interface Indicateur {
  libelle: string;
  valeur: number | string;
  unite?: string;
}

export interface Releve {
  plateforme: Plateforme;
  collecteLe: string;
  nombreReleves: number;
  indicateurs: Indicateur[];
  liens: { titre: string; url: string; valeur?: string }[];
  associes: string[];
}

export interface TermeCollecte {
  terme: string;
  tendance: string | null;
  releves: Releve[];
}

export const PLATEFORME_LABEL: Record<Plateforme, string> = {
  tiktok: 'TikTok',
  youtube: 'YouTube Shorts',
  google_trends: 'Google Trends',
  pinterest: 'Pinterest Trends',
  reddit: 'Reddit',
  creative_center: 'TikTok Creative Center',
};

const ORDRE: Plateforme[] = [
  'tiktok',
  'youtube',
  'google_trends',
  'pinterest',
  'reddit',
  'creative_center',
];

export function trierReleves(releves: Releve[]): Releve[] {
  return [...releves].sort(
    (a, b) => ORDRE.indexOf(a.plateforme) - ORDRE.indexOf(b.plateforme),
  );
}

const compact = new Intl.NumberFormat('fr-FR', {
  notation: 'compact',
  maximumFractionDigits: 1,
});
const entier = new Intl.NumberFormat('fr-FR');

export function formatIndicateur(i: Indicateur): string {
  if (typeof i.valeur === 'string') return i.valeur;
  if (i.unite === '%')
    return `${i.valeur > 0 ? '+' : ''}${entier.format(i.valeur)} %`;
  if (i.unite) return `${entier.format(i.valeur)} ${i.unite}`;
  return Math.abs(i.valeur) >= 10_000
    ? compact.format(i.valeur)
    : entier.format(i.valeur);
}

const memo = new Map<string, Promise<TermeCollecte[]>>();

/** Termes collectés pour une tendance ; liste vide si l'API ne répond pas. */
export function fetchCollecte(tendance: string): Promise<TermeCollecte[]> {
  let p = memo.get(tendance);
  if (!p) {
    p = fetch(`/api/collecte?tendance=${encodeURIComponent(tendance)}`)
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json() as Promise<{ termes: TermeCollecte[] }>;
      })
      .then((data) => data.termes)
      .catch(() => {
        memo.delete(tendance);
        return [];
      });
    memo.set(tendance, p);
  }
  return p;
}
