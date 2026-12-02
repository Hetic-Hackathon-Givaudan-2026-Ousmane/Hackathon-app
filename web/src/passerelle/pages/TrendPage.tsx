import { useEffect, useState } from 'react';
import { Link, Navigate, useNavigate, useParams } from 'react-router';
import { getSignal } from '../data/signals.ts';
import {
  articleUrl,
  CORE_TYPES,
  delayLabel,
  historicalDelay,
  keyFigureText,
  labelText,
  NO_LINK_LABEL,
  SOURCE_TYPE_LABEL,
  STAGE_LABEL,
  STAGE_ORDER,
  sourceTypeCount,
  universeStages,
  type Source,
  type Verdict,
  type VerdictResponse,
} from '../data/types.ts';
import { formatDate } from '../lib/format.ts';
import { answerOrigin, fetchVerdict } from '../lib/api.ts';
import {
  journal,
  statusesFor,
  useJournal,
  type SourceStatus,
} from '../lib/journal.ts';
import { useFocusOnMount } from '../lib/useFocusOnMount.ts';
import { AppHeader } from '../ui/AppHeader.tsx';
import { Badge } from '../ui/Badge.tsx';
import { Passerelle } from '../ui/Passerelle.tsx';
import ui from '../ui/ui.module.css';
import styles from './pages.module.css';

function verificationText(
  s: Pick<Source, 'label' | 'type'>,
  status: SourceStatus,
): string {
  if (labelText(s) === 'Récit de presse')
    return 'Récit de presse : non compté comme vérifié';
  if (status === 'verifiee') return 'Vérifiée par l’analyste';
  if (status === 'a-confirmer') return 'À confirmer par l’analyste';
  return 'Pas encore vérifiée par l’analyste';
}

const DECISION_CLASS: Record<Verdict, string> = {
  Suivre: ui.follow,
  Observer: ui.watch,
  Ignorer: ui.ignore,
};

export default function TrendPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const signal = getSignal(id);
  const j = useJournal();
  const [proposal, setProposal] = useState<VerdictResponse | null>(null);
  const [justSaved, setJustSaved] = useState(false);
  const titleRef = useFocusOnMount<HTMLHeadingElement>(id);

  useEffect(() => {
    if (!signal) return;
    let live = true;
    setProposal(null);
    fetchVerdict(signal).then((r) => live && setProposal(r));
    return () => {
      live = false;
    };
  }, [signal]);

  useEffect(() => {
    if (signal) document.title = `${signal.name} : Passerelle`;
    return () => {
      document.title = 'Passerelle';
    };
  }, [signal]);

  if (!signal) return <Navigate to="/" replace />;

  const decision = j.decisions[signal.id]?.verdict ?? null;
  const statuses = statusesFor(j, signal.id, signal.sources.length);
  const coreSources = signal.sources
    .map((s, index) => ({ s, status: statuses[index] }))
    .filter(({ s }) => CORE_TYPES.includes(s.type));
  const types = sourceTypeCount(signal);
  const delay = historicalDelay(signal);
  const { gout, parfum } = universeStages(signal);
  const stageIndex = gout.stage ? STAGE_ORDER.indexOf(gout.stage) : -1;
  const outlets = [
    ...new Set(signal.sources.map((s) => s.outlet.split(',')[0])),
  ].join(' ; ');

  const decide = (v: Verdict) => {
    journal.setDecision(signal.id, v);
    setJustSaved(true);
    if (v === 'Suivre') navigate(`/tendance/${signal.id}/brief`);
  };

  return (
    <div className={styles.shell} data-bar="decision">
      <AppHeader
        tag={signal.isSimulated ? 'Données simulées' : 'Cas de démonstration'}
      />

      <main className={styles.main}>
        <section aria-labelledby="trend-title">
          <h1 id="trend-title" ref={titleRef} tabIndex={-1}>
            {signal.name}
          </h1>
          <p className={styles.subtitle}>{signal.hook}</p>
        </section>

        <section
          className={styles.metrics}
          aria-label="Indicateurs de tendance"
        >
          <article className={`${ui.card} ${styles.metric} ${styles.cycle}`}>
            <p className={ui.label}>Stades du cycle</p>
            <p className={ui.value}>Goût · {gout.label}</p>
            <p className={`${ui.value} ${parfum.stage ? '' : ui.pending}`}>
              Parfum · {parfum.label}
            </p>
            <div className={styles.cycleScale}>
              <div className={styles.cycleTrack} aria-hidden="true">
                {STAGE_ORDER.map((s, i) => (
                  <span
                    key={s}
                    className={styles.cycleDot}
                    data-active={i === stageIndex || undefined}
                  />
                ))}
              </div>
              <ol
                className={styles.cycleLabels}
                aria-label="Stades du cycle du goût"
              >
                {STAGE_ORDER.map((s, i) => (
                  <li
                    key={s}
                    data-active={i === stageIndex || undefined}
                    aria-current={i === stageIndex ? 'step' : undefined}
                  >
                    {STAGE_LABEL[s]}
                  </li>
                ))}
              </ol>
            </div>
          </article>
          <article className={`${ui.card} ${styles.metric}`}>
            <p className={ui.label}>Sources croisées</p>
            <p className={ui.value}>
              {types} type{types > 1 ? 's' : ''} de sources sur 3
            </p>
          </article>
          <article className={`${ui.card} ${styles.metric}`}>
            <p className={ui.label}>Délai goût vers parfum</p>
            <p className={`${ui.value} ${delay ? '' : ui.pending}`}>
              {delayLabel(signal)}
            </p>
            {delay ? (
              <p className={ui.label}>
                {delay.from.when} : {delay.from.text} → {delay.to.when} :{' '}
                {delay.to.text}. Intervalle historique entre les événements
                retenus, précision au mois ; ni prévision ni preuve de
                causalité.
              </p>
            ) : null}
          </article>
        </section>

        <div className={styles.contentGrid}>
          <section aria-labelledby="bridge-title" className={styles.minw}>
            <h2 id="bridge-title" className={styles.h2}>
              La passerelle
            </h2>
            <Passerelle signal={signal} />
          </section>

          <section aria-labelledby="sources-title" className={styles.minw}>
            <h2 id="sources-title" className={styles.h2}>
              Sources croisées
            </h2>
            <ul className={styles.sourceList}>
              {CORE_TYPES.map((t) => {
                const items = coreSources.filter(({ s }) => s.type === t);
                if (!items.length) {
                  return (
                    <li key={t} className={`${ui.card} ${styles.sourceCard}`}>
                      <div>
                        <p className={ui.label}>{SOURCE_TYPE_LABEL[t]}</p>
                        <p className={styles.mutedText}>Aucune source</p>
                      </div>
                    </li>
                  );
                }
                return items.map(({ s, status }, i) => (
                  <li
                    key={`${t}-${i}`}
                    className={`${ui.card} ${styles.sourceCard}`}
                  >
                    <div>
                      <p className={ui.label}>{SOURCE_TYPE_LABEL[t]}</p>
                      <p>{s.excerpt}</p>
                      <p className={styles.small}>
                        {s.outlet} · {formatDate(s.date)}
                      </p>
                      <p className={s.keyFigure ? undefined : ui.pending}>
                        {keyFigureText(s)}
                      </p>
                      <p className={styles.small}>
                        {verificationText(s, status)}
                      </p>
                      {articleUrl(s) ? (
                        <a
                          className={ui.link}
                          href={articleUrl(s) ?? undefined}
                          target="_blank"
                          rel="noreferrer noopener"
                          aria-label={`Ouvrir l’article : ${s.outlet} (nouvel onglet)`}
                        >
                          Ouvrir l’article
                        </a>
                      ) : (
                        <span className={ui.pending}>{NO_LINK_LABEL}</span>
                      )}
                    </div>
                    <Badge kind={s.label === 'Fait' ? 'fait' : 'recit'}>
                      {labelText(s)}
                    </Badge>
                  </li>
                ));
              })}
            </ul>
            <p className={styles.note}>
              {signal.isSimulated
                ? 'Données simulées pour la démonstration.'
                : `Données de démonstration : ${outlets}.`}
            </p>
            <Link to={`/tendance/${signal.id}/sources`} className={ui.link}>
              Voir les sources
            </Link>
          </section>
        </div>
      </main>

      <aside className={styles.decisionBar} aria-label="Décision">
        <div className={styles.barInner}>
          <div className={styles.proposal}>
            {proposal ? (
              <>
                <p className={styles.proposalTitle}>
                  Proposition de Passerelle :{' '}
                  <strong>{proposal.verdict}</strong>
                </p>
                <p className={styles.justification}>
                  {proposal.justification} La décision reste la vôtre.
                </p>
                <p className={styles.proposalNote}>
                  {answerOrigin(proposal)}
                  <span className={styles.limits}>
                    {' : à confirmer, '}
                    {proposal.limites.charAt(0).toLowerCase() +
                      proposal.limites.slice(1)}
                  </span>
                </p>
                {proposal.message && <p role="status">{proposal.message}</p>}
              </>
            ) : (
              <p className={styles.proposalTitle} role="status">
                Analyse des sources en cours
              </p>
            )}
          </div>
          <div className={styles.decisionActions}>
            <div
              className={styles.buttons}
              role="group"
              aria-label="Votre décision"
            >
              {(['Suivre', 'Observer', 'Ignorer'] as Verdict[]).map((v) => (
                <button
                  key={v}
                  type="button"
                  className={`${ui.button} ${DECISION_CLASS[v]}`}
                  aria-pressed={decision === v}
                  onClick={() => decide(v)}
                >
                  {v}
                </button>
              ))}
            </div>
            <p className={styles.proposalNote} role="status" aria-live="polite">
              {decision
                ? justSaved
                  ? 'Décision enregistrée dans votre suivi.'
                  : `Votre décision : ${decision}.`
                : ' '}
            </p>
          </div>
        </div>
      </aside>
    </div>
  );
}
