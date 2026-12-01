import { useEffect, useState } from 'react';
import { ApiError, get } from '../lib/api';
import type { AlertRow, AuditRow } from '../types';
import { Card, ErrorText } from '../components/ui';

interface ListResult<T> {
  items: T[];
  total: number;
}

function isListResult<T>(value: unknown): value is ListResult<T> {
  return typeof value === 'object' && value !== null && Array.isArray((value as { items?: unknown }).items);
}

export function AuditPage({ kind }: { kind: 'audit' | 'alerts' }) {
  const [rows, setRows] = useState<Array<AuditRow | AlertRow>>([]);
  const [error, setError] = useState('');

  useEffect(() => {
    const path = kind === 'audit' ? '/api/audit?limit=100' : '/api/alerts?limit=100';
    get<unknown>(path).then((data) => {
      if (!isListResult<AuditRow | AlertRow>(data)) {
        throw new Error('接口返回结构不符合预期');
      }
      setRows(data.items);
      setError('');
    }).catch((caught: unknown) => {
      setError(caught instanceof ApiError ? caught.message : String(caught));
    });
  }, [kind]);

  const isAudit = (row: AuditRow | AlertRow): row is AuditRow => 'audit_id' in row;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>{kind === 'audit' ? '审计流水' : '告警流水'}</h1>
          <p>{kind === 'audit' ? 'append-only，按 audit_id 排序' : '独立监控库，壳停不影响告警'}</p>
        </div>
      </div>
      <Card title={kind === 'audit' ? '审计事件' : '告警触达'}>
        <ErrorText message={error} />
        <table>
          <thead>
            <tr>
              <th>ID</th>
              <th>类型</th>
              <th>动作</th>
              <th>结果</th>
              <th>环境</th>
              <th>时间</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={isAudit(row) ? row.audit_id : row.alert_id}>
                <td>{isAudit(row) ? row.audit_id : row.alert_id}</td>
                <td>{row.event_type}</td>
                <td>{isAudit(row) ? `${row.action} · ${row.actor}` : `${row.severity} · ${row.channel}`}</td>
                <td>{isAudit(row) ? row.result : row.delivered === 1 ? 'delivered' : 'pending'}</td>
                <td>{isAudit(row) ? row.env : 'MONITOR'}</td>
                <td>{isAudit(row) ? row.occurred_at : row.created_at}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </>
  );
}
