import { useEffect, useState } from 'react';
import {
  fetchCollecte,
  formatIndicateur,
  PLATEFORME_LABEL,
  trierReleves,
  type TermeCollecte,
} from '../lib/collecte.ts';
import styles from './CollectePanel.module.css';
import ui from './ui.module.css';

const date = new Intl.DateTimeFormat('fr-FR', {
  day: 'numeric',
  month: 'short',
  hour: '2-digit',
  minute: '2-digit',
});

/** Relevés réels des plateformes pour les termes rattachés à la tendance. Rien si aucune collecte. */
export function CollectePanel({ tendance }: { tendance: string }) {
  const [termes, setTermes] = useState<TermeCollecte[] | null>(null);
  const [actif, setActif] = useState(0);

  useEffect(() => {
    let live = true;
    setTermes(null);
    setActif(0);
    fetchCollecte(tendance).then((t) => live && setTermes(t));
    return () => {
      live = false;
    };
  }, [tendance]);

  if (!termes?.length) return null;
  const terme = termes[Math.min(actif, termes.length - 1)];

  return (
    <section aria-labelledby="collecte-title" className={styles.section}>
      <h2 id="collecte-title" className={styles.title}>
        Collecte sur les plateformes
      </h2>
      <p className={styles.intro}>
        Relevés automatiques, par terme de recherche. Chiffres bruts des
        plateformes, à interpréter avec l’analyste.
      </p>
      <div className={styles.tabs} role="tablist" aria-label="Termes suivis">
        {termes.map((t, i) => (
          <button
            key={t.terme}
            type="button"
            role="tab"
            id={`terme-${i}`}
            aria-selected={t === terme}
            aria-controls="collecte-terme"
            className={styles.tab}
            onClick={() => setActif(i)}
          >
            {t.terme}
          </button>
        ))}
      </div>
      <div
        id="collecte-terme"
        role="tabpanel"
        aria-labelledby={`terme-${termes.indexOf(terme)}`}
        className={styles.grid}
      >
        {trierReleves(terme.releves).map((r) => (
          <article
            key={r.plateforme}
            className={`${ui.card} ${styles.card}`}
            aria-label={PLATEFORME_LABEL[r.plateforme]}
          >
            <header className={styles.head}>
              <h3 className={styles.platform}>
                {PLATEFORME_LABEL[r.plateforme]}
              </h3>
              <p className={ui.label}>
                <time dateTime={r.collecteLe}>
                  {date.format(new Date(r.collecteLe))}
                </time>
                {r.nombreReleves > 1 ? ` · ${r.nombreReleves} relevés` : ''}
              </p>
            </header>
            <dl className={styles.metrics}>
              {r.indicateurs.map((i) => (
                <div key={i.libelle}>
                  <dt className={ui.label}>{i.libelle}</dt>
                  <dd>{formatIndicateur(i)}</dd>
                </div>
              ))}
            </dl>
            {r.associes.length > 0 && (
              <div>
                <p className={ui.label}>Recherches associées</p>
                <ul className={styles.chips}>
                  {r.associes.slice(0, 8).map((a) => (
                    <li key={a}>{a}</li>
                  ))}
                </ul>
              </div>
            )}
            {r.liens.length > 0 && (
              <div>
                <p className={ui.label}>Contenus les plus vus</p>
                <ul className={styles.links}>
                  {r.liens.map((l) => (
                    <li key={l.url}>
                      <a
                        href={l.url}
                        target="_blank"
                        rel="noreferrer noopener"
                        className={ui.link}
                      >
                        {l.titre}
                      </a>
                      {l.valeur && (
                        <span className={styles.linkValue}>{l.valeur}</span>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </article>
        ))}
      </div>
    </section>
  );
}
