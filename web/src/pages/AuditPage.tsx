import { useEffect, useState } from 'react';
import { ApiError, get } from '../lib/api';
import type { AlertRow, AuditRow, ClipMetrics } from '../types';
import { Card, ErrorText } from '../components/ui';

interface ListResult<T> {
  items: T[];
  total: number;
}

function isListResult<T>(value: unknown): value is ListResult<T> {
  return typeof value === 'object' && value !== null && Array.isArray((value as { items?: unknown }).items);
}

function isClipMetrics(value: unknown): value is ClipMetrics {
  if (typeof value !== 'object' || value === null) return false;
  const candidate = value as Partial<ClipMetrics>;
  return typeof candidate.hit_count === 'number'
    && typeof candidate.unmatched_count === 'number'
    && typeof candidate.play_count === 'number'
    && Array.isArray(candidate.top_clips)
    && Array.isArray(candidate.top_unmatched_phrases);
}

function MetricsView() {
  const [data, setData] = useState<ClipMetrics | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    get<unknown>('/api/metrics/clips?limit=50').then((value) => {
      if (!active) return;
      if (!isClipMetrics(value)) {
        throw new Error('指标接口返回结构不符合预期');
      }
      setData(value);
      setError('');
      setLoading(false);
    }).catch((caught: unknown) => {
      if (!active) return;
      setError(caught instanceof ApiError ? caught.message : String(caught));
      setLoading(false);
    });
    return () => { active = false; };
  }, []);

  return (
    <>
      <div className="page-head">
        <div>
          <h1>命中看板</h1>
          <p>只读聚合：命中 / 播放 / 未命中 Top 问法 / 切片使用分布</p>
        </div>
      </div>
      <Card title="切片命中概览">
        <ErrorText message={error} />
        {loading ? <p className="hint">加载中…</p> : null}
        {data ? (
          <>
            <div className="grid cols-3">
              <Stat label="命中事件" value={String(data.hit_count)} />
              <Stat label="播放事件" value={String(data.play_count)} />
              <Stat label="未命中" value={String(data.unmatched_count)} />
            </div>
            <h3>未命中 Top 问法</h3>
            {data.top_unmatched_phrases.length === 0 ? (
              <p className="hint">暂无未命中记录。</p>
            ) : (
              <table>
                <thead><tr><th>问法</th><th>次数</th></tr></thead>
                <tbody>
                  {data.top_unmatched_phrases.map((row) => (
                    <tr key={row.trigger_phrase}>
                      <td>{row.trigger_phrase}</td>
                      <td>{row.count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            <h3>切片使用分布</h3>
            {data.top_clips.length === 0 ? (
              <p className="hint">暂无播放记录。</p>
            ) : (
              <table>
                <thead><tr><th>切片</th><th>播放次数</th></tr></thead>
                <tbody>
                  {data.top_clips.map((row) => (
                    <tr key={row.clip_id}>
                      <td>{row.clip_id}</td>
                      <td>{row.count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            <p className="hint">数据来源：{data.source}</p>
          </>
        ) : null}
      </Card>
    </>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="stat">
      <span className="stat-label">{label}</span>
      <strong className="stat-value">{value}</strong>
    </div>
  );
}

export function AuditPage({ kind }: { kind: 'audit' | 'alerts' | 'metrics' }) {
  const [rows, setRows] = useState<Array<AuditRow | AlertRow>>([]);
  const [error, setError] = useState('');

  useEffect(() => {
    if (kind === 'metrics') return;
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

  if (kind === 'metrics') return <MetricsView />;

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
