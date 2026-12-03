import type { ReactNode } from 'react';
import styles from './Disclosure.module.css';

/** Section dépliable native : accessible au clavier, état annoncé par le navigateur. */
export function Disclosure({
  title,
  hint,
  children,
}: {
  title: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <details className={styles.disclosure}>
      <summary className={styles.summary}>
        <span className={styles.title}>{title}</span>
        {hint ? <span className={styles.hint}>{hint}</span> : null}
      </summary>
      <div className={styles.body}>{children}</div>
    </details>
  );
}
