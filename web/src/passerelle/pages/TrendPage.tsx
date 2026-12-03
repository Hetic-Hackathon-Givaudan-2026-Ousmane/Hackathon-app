import { useEffect, useRef, useState } from 'react';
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
  NO_TRACE_LABEL,
  SOURCE_TYPE_LABEL,
  sourceTypeCount,
  universeStages,
  type Source,
  type Verdict,
  type VerdictResponse,
} from '../data/types.ts';
import { formatDate } from '../lib/format.ts';
import { answerOrigin, fetchVerdict, originLabel } from '../lib/api.ts';
import { summarizeRecommendation } from '../lib/summary.ts';
import {
  journal,
  statusesFor,
  useJournal,
  type SourceStatus,
} from '../lib/journal.ts';
import { useFocusOnMount } from '../lib/useFocusOnMount.ts';
import { AppHeader } from '../ui/AppHeader.tsx';
import { Badge } from '../ui/Badge.tsx';
import { Disclosure } from '../ui/Disclosure.tsx';
import { Passerelle } from '../ui/Passerelle.tsx';
import ui from '../ui/ui.module.css';
import styles from './pages.module.css';
import trend from './trend.module.css';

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

const VERDICT_TONE: Record<Verdict, string> = {
  Suivre: trend.toneFollow,
  Observer: trend.toneWatch,
  Ignorer: trend.toneIgnore,
};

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
  const [saveState, setSaveState] = useState<
    'idle' | 'saving' | 'saved' | 'error'
  >('idle');
  const titleRef = useFocusOnMount<HTMLHeadingElement>(id);

  const currentId = useRef(id);
  currentId.current = id;

  useEffect(() => {
    setSaveState('idle');
  }, [id]);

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
  const datesToConfirm = Boolean(delay?.from.caution || delay?.to.caution);
  const { gout, parfum } = universeStages(signal);
  const outlets = [
    ...new Set(signal.sources.map((s) => s.outlet.split(',')[0])),
  ].join(' ; ');
  const summary = proposal ? summarizeRecommendation(proposal) : null;
  const antecedents = signal.events.filter((e) => e.antecedent);

  const decide = async (v: Verdict) => {
    const trendId = signal.id;
    setSaveState('saving');
    const ok = await journal.setDecision(trendId, v);
    if (currentId.current !== trendId) return;
    setSaveState(ok ? 'saved' : 'error');
    if (ok && v === 'Suivre') navigate(`/tendance/${trendId}/brief`);
  };

  return (
    <div className={styles.shell}>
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

        <div className={trend.decisionRow}>
          <section
            className={`${trend.recommendation} ${proposal ? VERDICT_TONE[proposal.verdict] : ''}`}
            aria-labelledby="reco-title"
          >
            <h2 id="reco-title" className={trend.cardTitle}>
              Recommandation de Passerelle
            </h2>
            {proposal && summary ? (
              <>
                <p className={trend.verdictLine}>
                  <strong className={trend.verdict}>{proposal.verdict}</strong>
                  <span className={trend.origin}>{originLabel(proposal)}</span>
                </p>
                <p className={trend.lead}>{summary.lead}</p>
                {summary.reserve ? (
                  <p className={trend.reserve}>
                    <strong>Réserve principale :</strong> {summary.reserve}
                  </p>
                ) : null}
                {summary.simulated ? (
                  <p className={trend.reserve}>
                    <strong>Données simulées :</strong> {summary.simulated}
                  </p>
                ) : null}
                {proposal.source === 'secours' ? (
                  <p className={trend.reserve} role="status">
                    <strong>Résultat de secours :</strong>{' '}
                    {answerOrigin(proposal)}, à relire.
                    {proposal.message ? ` ${proposal.message}` : ''}
                  </p>
                ) : null}
              </>
            ) : (
              <p className={trend.lead} role="status">
                Analyse des sources en cours
              </p>
            )}
          </section>

          <section className={trend.decision} aria-labelledby="decision-title">
            <h2 id="decision-title" className={trend.cardTitle}>
              Votre décision
            </h2>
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
                  disabled={saveState === 'saving'}
                  onClick={() => void decide(v)}
                >
                  {v}
                </button>
              ))}
            </div>
            <dl className={trend.compare}>
              <div>
                <dt>Recommandation</dt>
                <dd>{proposal ? proposal.verdict : 'en cours'}</dd>
              </div>
              <div>
                <dt>Choix enregistré</dt>
                <dd>{decision ?? 'aucun'}</dd>
              </div>
            </dl>
            <p className={trend.status} role="status" aria-live="polite">
              {saveState !== 'saving' &&
              saveState !== 'error' &&
              decision &&
              proposal &&
              decision !== proposal.verdict
                ? 'Votre choix diffère de la recommandation : il reste le vôtre. '
                : ''}
              {saveState === 'saving'
                ? 'Enregistrement en cours…'
                : saveState === 'saved'
                  ? 'Décision enregistrée dans votre suivi.'
                  : saveState === 'error'
                    ? 'Échec de l’enregistrement : votre choix n’a pas été sauvegardé. Réessayez.'
                    : decision
                      ? ''
                      : 'La décision reste la vôtre.'}
            </p>
          </section>
        </div>

        <section className={trend.markers} aria-label="Repères de la tendance">
          <div className={trend.marker}>
            <p className={ui.label}>Stade de la tendance</p>
            <p className={trend.markerLine}>
              <span className={trend.tag} data-lane="gout">
                Goût
              </span>
              {gout.label}
            </p>
            <p
              className={`${trend.markerLine} ${parfum.label.startsWith(NO_TRACE_LABEL) ? ui.pending : ''}`}
            >
              <span className={trend.tag} data-lane="parfum">
                Parfum
              </span>
              {parfum.label}
            </p>
          </div>
          <div className={trend.marker}>
            <p className={ui.label}>Diversité des sources</p>
            <p className={trend.markerValue}>{types} types sur 3</p>
            <p className={trend.markerNote}>
              Indique la variété des sources, pas leur fiabilité.
            </p>
          </div>
          <div className={trend.marker}>
            <p className={ui.label}>Délai historique</p>
            {delay ? (
              <>
                <p className={trend.markerValue}>≈ {delay.months} mois</p>
                <p className={trend.markerNote}>
                  Intervalle historique
                  {datesToConfirm ? ' · dates à confirmer' : ''}
                </p>
                <p className={trend.markerNote}>
                  Ni prévision ni preuve de causalité
                </p>
              </>
            ) : (
              <p className={`${trend.markerValue} ${ui.pending}`}>
                {delayLabel(signal)}
              </p>
            )}
          </div>
        </section>

        <div className={trend.details}>
          <Disclosure
            title="Chronologie goût / parfum"
            hint="La passerelle entre alimentaire et parfumerie"
          >
            <Passerelle signal={signal} />
          </Disclosure>

          <Disclosure
            title="Sources"
            hint={`${signal.sources.length} sources, dont ${types} types croisés`}
          >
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
          </Disclosure>

          <Disclosure title="Comprendre la recommandation">
            {proposal ? (
              <>
                <div>
                  <h3 className={trend.h3}>Justification complète</h3>
                  <p>{proposal.justification}</p>
                </div>
                <div>
                  <h3 className={trend.h3}>Limites</h3>
                  <p>{proposal.limites}</p>
                </div>
              </>
            ) : (
              <p role="status">Analyse des sources en cours</p>
            )}
          </Disclosure>

          <Disclosure title="Délai historique : bornes et références">
            {delay ? (
              <>
                <p>
                  {delayLabel(signal)}. Calcul : {delay.from.date} →{' '}
                  {delay.to.date}, soit {delay.months} mois (précision au mois).
                  Intervalle historique entre les événements retenus ; ni
                  prévision ni preuve de causalité.
                </p>
                <ul className={trend.bounds}>
                  {[
                    { role: 'Départ (goût)', e: delay.from },
                    { role: 'Arrivée (parfum)', e: delay.to },
                    ...antecedents.map((e) => ({
                      role: 'Antécédent (hors calcul)',
                      e,
                    })),
                  ].map(({ role, e }, i) => (
                    <li key={i}>
                      <p className={ui.label}>{role}</p>
                      <p>
                        {e.when} : {e.text}
                      </p>
                      {e.reference ? (
                        <p className={styles.small}>
                          {e.reference.outlet}
                          {e.reference.date
                            ? ` · ${formatDate(e.reference.date)}`
                            : ''}
                          {' · '}
                          {e.reference.url ? (
                            <a
                              className={ui.link}
                              href={e.reference.url}
                              target="_blank"
                              rel="noreferrer noopener"
                            >
                              Ouvrir la référence
                            </a>
                          ) : (
                            <span className={ui.pending}>{NO_LINK_LABEL}</span>
                          )}
                        </p>
                      ) : null}
                      {e.caution ? (
                        <p className={styles.small}>{e.caution}</p>
                      ) : null}
                    </li>
                  ))}
                </ul>
              </>
            ) : (
              <p>
                Délai non documenté : la fiche ne contient pas deux événements
                datés, l’un côté goût et l’autre côté parfum.
              </p>
            )}
          </Disclosure>

          <Disclosure title="Détails de l’analyse">
            {proposal ? (
              <>
                <p>{answerOrigin(proposal)}</p>
                {proposal.message ? <p>{proposal.message}</p> : null}
              </>
            ) : (
              <p role="status">Analyse des sources en cours</p>
            )}
          </Disclosure>
        </div>
      </main>
    </div>
  );
}
