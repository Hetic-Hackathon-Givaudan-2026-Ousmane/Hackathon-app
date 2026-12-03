/* Contrat des relevés de collecte (tools/collecte/sync.py vers POST /api/collecte). */
import { timingSafeEqual } from 'node:crypto';

export const PLATEFORMES = [
  'tiktok',
  'youtube',
  'google_trends',
  'pinterest',
  'reddit',
  'creative_center',
] as const;
export type Plateforme = (typeof PLATEFORMES)[number];

export interface Indicateur {
  libelle: string;
  valeur: number | string;
  unite?: string;
}
export interface Lien {
  titre: string;
  url: string;
  valeur?: string;
}
export interface Contenu {
  indicateurs: Indicateur[];
  liens: Lien[];
  associes: string[];
}
export interface Releve extends Contenu {
  terme: string;
  plateforme: Plateforme;
  collecteLe: string;
}
export interface TermeLie {
  terme: string;
  tendance: string | null;
}

const MAX_RELEVES = 200;

export class ErreurReleve extends Error {}

function texte(v: unknown, champ: string, max: number): string {
  if (typeof v !== 'string' || !v.trim() || v.length > max)
    throw new ErreurReleve(`${champ} invalide`);
  return v.trim();
}

function texteOptionnel(v: unknown, champ: string, max: number) {
  return v === undefined ? undefined : texte(v, champ, max);
}

function liste(v: unknown, champ: string, max: number): unknown[] {
  if (v === undefined) return [];
  if (!Array.isArray(v) || v.length > max)
    throw new ErreurReleve(`${champ} invalide`);
  return v;
}

function objet(v: unknown, champ: string): Record<string, unknown> {
  if (typeof v !== 'object' || v === null || Array.isArray(v))
    throw new ErreurReleve(`${champ} invalide`);
  return v as Record<string, unknown>;
}

function indicateur(v: unknown): Indicateur {
  const o = objet(v, 'indicateur');
  const valeur = o.valeur;
  if (
    !(typeof valeur === 'number' && Number.isFinite(valeur)) &&
    !(typeof valeur === 'string' && valeur.length <= 120)
  )
    throw new ErreurReleve('valeur d’indicateur invalide');
  return {
    libelle: texte(o.libelle, 'libellé', 80),
    valeur,
    ...(o.unite !== undefined ? { unite: texte(o.unite, 'unité', 20) } : {}),
  };
}

function lien(v: unknown): Lien {
  const o = objet(v, 'lien');
  const url = texte(o.url, 'url', 500);
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    throw new ErreurReleve('url invalide');
  }
  if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:')
    throw new ErreurReleve('url invalide');
  const valeur = texteOptionnel(o.valeur, 'valeur de lien', 60);
  return {
    titre: texte(o.titre, 'titre', 200),
    url: parsed.href,
    ...(valeur ? { valeur } : {}),
  };
}

function releve(v: unknown): Releve {
  const o = objet(v, 'relevé');
  const plateforme = o.plateforme;
  if (
    typeof plateforme !== 'string' ||
    !(PLATEFORMES as readonly string[]).includes(plateforme)
  )
    throw new ErreurReleve('plateforme invalide');
  const date = new Date(texte(o.collecteLe, 'collecteLe', 40));
  if (Number.isNaN(date.getTime()))
    throw new ErreurReleve('collecteLe invalide');
  return {
    terme: texte(o.terme, 'terme', 120).toLowerCase(),
    plateforme: plateforme as Plateforme,
    collecteLe: date.toISOString(),
    indicateurs: liste(o.indicateurs, 'indicateurs', 16).map(indicateur),
    liens: liste(o.liens, 'liens', 10).map(lien),
    associes: liste(o.associes, 'associes', 20).map((x) =>
      texte(x, 'terme associé', 120),
    ),
  };
}

/** Valide le corps de POST /api/collecte ; lève ErreurReleve si invalide. */
export function lireEnvoi(body: unknown): {
  termes: TermeLie[];
  releves: Releve[];
} {
  const o = objet(body, 'corps');
  const releves = liste(o.releves, 'releves', MAX_RELEVES).map(releve);
  const termes = liste(o.termes, 'termes', MAX_RELEVES).map((v) => {
    const t = objet(v, 'terme');
    const tendance =
      t.tendance === null || t.tendance === undefined
        ? null
        : texte(t.tendance, 'tendance', 80);
    return { terme: texte(t.terme, 'terme', 120).toLowerCase(), tendance };
  });
  return { termes, releves };
}

/** Compare le jeton Bearer au jeton attendu, en temps constant. */
export function jetonValide(header: string | undefined, attendu: string) {
  const recu = Buffer.from(header?.replace(/^Bearer\s+/i, '') ?? '');
  const ref = Buffer.from(attendu);
  return recu.length === ref.length && timingSafeEqual(recu, ref);
}
