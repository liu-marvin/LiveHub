import type { ReactNode, CSSProperties } from 'react';

export function Card({ title, badge, children, className, style }: {
  title: string;
  badge?: ReactNode;
  children: ReactNode;
  className?: string;
  style?: CSSProperties;
}) {
  return (
    <section className={`card ${className ?? ''}`} style={style}>
      <h2 className={badge === undefined ? undefined : 'card-title'}>
        <span>{title}</span>
        {badge === undefined ? null : <span className="card-badge">{badge}</span>}
      </h2>
      {children}
    </section>
  );
}

export function Stat({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="stat">
      <strong>{value}</strong>
      <span>{label}</span>
    </div>
  );
}

export function ErrorText({ message }: { message: string }) {
  return message ? <p className="error" role="alert">{message}</p> : null;
}
