import { useState, useEffect, useRef, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import api from '../api';
import { Play, Square, ExternalLink, X, Loader, CheckCircle, AlertTriangle, Ban, ListChecks, Inbox } from 'lucide-react';
import './ProcessingQueue.css';

const ACTIVE_STATUSES = ['PENDING', 'PROCESSING', 'SUMMARIZING', 'SYNCING', 'INSERTING'];
const MAX_TRACKED = 30;
const POLL_MS = 2500;

const STATUS_LABEL: Record<string, string> = {
  PENDING: 'Na fila',
  PROCESSING: 'Processando mídias',
  SYNCING: 'Sincronizando imagens',
  SUMMARIZING: 'Gerando resumo com IA',
  INSERTING: 'Inserindo no Center',
  COMPLETED: 'Pronto para revisão',
  ERROR: 'Erro',
  CANCELLED: 'Cancelado',
};

// Progresso aproximado por etapa (o pipeline não expõe porcentagem real)
const STATUS_PROGRESS: Record<string, number> = {
  PENDING: 5, PROCESSING: 35, SYNCING: 55, SUMMARIZING: 75, INSERTING: 90,
  COMPLETED: 100, ERROR: 100, CANCELLED: 100,
};

interface TrackerItem {
  sessionId: string;
  ficha: string;
  status: string;
  contactName: string | null;
  errorMessage: string | null;
  hasSummary: boolean;
  lastLog: string | null;
  logCount: number;
  createdAt: string;
}

// do_insert_center fica sempre false: a opção foi escondida do front por enquanto (o backend continua suportando)
const DEFAULT_OPTIONS = { do_transcribe: true, do_upload_images: true, do_summary: true, do_insert_center: false };

const storageKey = () => {
  try {
    const raw = localStorage.getItem('user');
    const id = raw ? JSON.parse(raw).id : null;
    return `velox:fila:${id || 'anon'}`;
  } catch {
    return 'velox:fila:anon';
  }
};

const loadTracked = (): string[] => {
  try {
    const raw = localStorage.getItem(storageKey());
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter(x => typeof x === 'string') : [];
  } catch {
    return [];
  }
};

const saveTracked = (ids: string[]) => {
  try { localStorage.setItem(storageKey(), JSON.stringify(ids.slice(0, MAX_TRACKED))); } catch { /* ignora */ }
};

const errDetail = (e: unknown, fallback: string): string => {
  const detail = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === 'string' ? detail : fallback;
};

const fmtTime = (iso: string) => {
  try {
    return new Date(iso).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
  } catch {
    return '';
  }
};

export const ProcessingQueue = () => {
  const navigate = useNavigate();
  const [url, setUrl] = useState('');
  const [ficha, setFicha] = useState('');
  const [options, setOptions] = useState(DEFAULT_OPTIONS);
  const [starting, setStarting] = useState(false);
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'error'; text: string } | null>(null);
  const [tracked, setTracked] = useState<string[]>(loadTracked);
  const [items, setItems] = useState<Record<string, TrackerItem>>({});

  const trackedRef = useRef(tracked);
  useEffect(() => { trackedRef.current = tracked; }, [tracked]);

  const updateTracked = useCallback((fn: (prev: string[]) => string[]) => {
    setTracked(prev => {
      const next = fn(prev).slice(0, MAX_TRACKED);
      saveTracked(next);
      return next;
    });
  }, []);

  const refresh = useCallback(async () => {
    const ids = trackedRef.current;
    const res = await api.get('/sessions/tracker', { params: { ids: ids.join(',') } });
    const list: TrackerItem[] = res.data.items ?? [];
    const map: Record<string, TrackerItem> = {};
    list.forEach(it => { map[it.sessionId] = it; });
    setItems(map);
    // Processamentos ativos do usuário iniciados em outra aba/computador entram na fila
    const missing = list.filter(it => !ids.includes(it.sessionId)).map(it => it.sessionId);
    if (missing.length) updateTracked(prev => [...missing.filter(m => !prev.includes(m)), ...prev]);
  }, [updateTracked]);

  // Polling em lote (uma requisição para todos os processamentos)
  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try { await refresh(); } catch { /* erro transitório: tenta de novo no próximo ciclo */ }
      if (!stopped) timer = setTimeout(tick, POLL_MS);
    };
    tick();
    return () => { stopped = true; clearTimeout(timer); };
  }, [refresh]);

  const handleStart = async () => {
    if (!url.trim() || !ficha.trim()) return;
    setStarting(true);
    setFeedback(null);
    try {
      const res = await api.post('/sessions/start', { url: url.trim(), ficha: ficha.trim(), ...options });
      const sid: string = res.data.sessionId;
      updateTracked(prev => [sid, ...prev.filter(id => id !== sid)]);
      setFeedback({ type: 'ok', text: `Ficha ${ficha.trim()} adicionada à fila. Você já pode iniciar outra.` });
      setUrl('');
      setFicha('');
      trackedRef.current = [sid, ...trackedRef.current.filter(id => id !== sid)];
      refresh().catch(() => {});
    } catch (e) {
      setFeedback({ type: 'error', text: errDetail(e, 'Erro ao iniciar processamento') });
    } finally {
      setStarting(false);
    }
  };

  const handleStop = async (sid: string) => {
    try {
      await api.post(`/sessions/${sid}/cancel`);
      refresh().catch(() => {});
    } catch (e) {
      alert(errDetail(e, 'Erro ao cancelar'));
    }
  };

  const handleRemove = (sid: string) => updateTracked(prev => prev.filter(id => id !== sid));

  const handleClearFinished = () =>
    updateTracked(prev => prev.filter(id => {
      const it = items[id];
      return !it || ACTIVE_STATUSES.includes(it.status);
    }));

  const openDetail = (sid: string) => navigate(`/dashboard?sessionId=${encodeURIComponent(sid)}`);

  const toggleOption = (key: keyof typeof options) =>
    setOptions(prev => ({ ...prev, [key]: !prev[key] }));

  const rows = tracked.map(id => items[id]).filter(Boolean) as TrackerItem[];
  const activeCount = rows.filter(r => ACTIVE_STATUSES.includes(r.status)).length;
  const finishedCount = rows.length - activeCount;

  const statusIcon = (status: string) => {
    if (ACTIVE_STATUSES.includes(status)) return <Loader size={14} className="spin" />;
    if (status === 'COMPLETED') return <CheckCircle size={14} />;
    if (status === 'ERROR') return <AlertTriangle size={14} />;
    return <Ban size={14} />;
  };

  return (
    <div className="app-container">
      <div className="content queue-content">
        <div className="queue-grid">

          {/* Formulário — sempre liberado, mesmo com processamentos em andamento */}
          <div className="glass-panel card queue-form">
            <h2 className="card-title">Nova Ocorrência</h2>
            <form onSubmit={e => { e.preventDefault(); handleStart(); }}>
              <div className="input-group">
                <label htmlFor="q-url">URL do Velox</label>
                <input id="q-url" type="text" className="input-control"
                  placeholder="https://app.velox.run/chat?sessionId=..."
                  value={url} onChange={e => setUrl(e.target.value)} />
              </div>

              <div className="input-group">
                <label htmlFor="q-ficha">Número da Ficha</label>
                <input id="q-ficha" type="text" className="input-control"
                  placeholder="Ex: 12345"
                  value={ficha} onChange={e => setFicha(e.target.value)} />
              </div>

              <div className="input-group">
                <label>Opções do Pipeline</label>
                <div className="queue-options">
                  <label className="option-item">
                    <input type="checkbox" checked={options.do_transcribe} onChange={() => toggleOption('do_transcribe')} />
                    Transcrever áudios
                  </label>
                  <label className="option-item">
                    <input type="checkbox" checked={options.do_upload_images} onChange={() => toggleOption('do_upload_images')} />
                    Enviar imagens ao Drive
                  </label>
                  <label className="option-item">
                    <input type="checkbox" checked={options.do_summary} onChange={() => toggleOption('do_summary')} />
                    Gerar resumo com IA
                  </label>
                </div>
              </div>

              <button type="submit" className="btn btn-primary queue-start-btn"
                disabled={starting || !url.trim() || !ficha.trim()}>
                {starting ? <Loader size={18} className="spin" /> : <Play size={18} />}
                {starting ? 'Iniciando...' : 'Iniciar Processamento'}
              </button>
            </form>

            {feedback && (
              <p className={`queue-feedback ${feedback.type}`} role="status">{feedback.text}</p>
            )}
          </div>

          {/* Fila de processamentos */}
          <div className="glass-panel card queue-panel">
            <div className="queue-header">
              <h2 className="card-title" style={{ marginBottom: 0 }}>
                <ListChecks size={20} /> Processamentos
              </h2>
              <div className="queue-header-right">
                <span className="queue-counter">{activeCount} em andamento</span>
                {finishedCount > 0 && (
                  <button className="queue-link-btn" onClick={handleClearFinished}>
                    Limpar finalizados
                  </button>
                )}
              </div>
            </div>

            {rows.length === 0 ? (
              <div className="queue-empty">
                <Inbox size={44} strokeWidth={1.5} />
                <p className="queue-empty-title">Nenhum processamento na fila</p>
                <p>Inicie uma ocorrência ao lado — você pode iniciar várias ao mesmo tempo e acompanhar todas aqui.</p>
              </div>
            ) : (
              <ul className="queue-list">
                {rows.map(it => {
                  const active = ACTIVE_STATUSES.includes(it.status);
                  return (
                    <li key={it.sessionId} className={`queue-item status-${it.status.toLowerCase()}`}>
                      <div className="queue-item-top">
                        <div className="queue-item-title">
                          <strong>Ficha {it.ficha || '—'}</strong>
                          {it.contactName && <span className="queue-contact">{it.contactName}</span>}
                        </div>
                        <span className={`queue-chip chip-${it.status.toLowerCase()}`}>
                          {statusIcon(it.status)} {STATUS_LABEL[it.status] ?? it.status}
                        </span>
                      </div>

                      <div className="queue-progress" aria-hidden="true">
                        <div className="queue-progress-bar" style={{ width: `${STATUS_PROGRESS[it.status] ?? 0}%` }} />
                      </div>

                      <div className="queue-log" title={it.lastLog || ''}>
                        {it.status === 'ERROR' && it.errorMessage
                          ? it.errorMessage
                          : it.lastLog || (active ? 'Aguardando logs...' : '—')}
                      </div>

                      <div className="queue-item-bottom">
                        <span className="queue-meta">Iniciado às {fmtTime(it.createdAt)}</span>
                        <div className="queue-actions">
                          <button className="queue-btn" onClick={() => openDetail(it.sessionId)}>
                            <ExternalLink size={14} /> {it.status === 'COMPLETED' ? 'Revisar' : 'Detalhes'}
                          </button>
                          {active ? (
                            <button className="queue-btn danger" onClick={() => handleStop(it.sessionId)}>
                              <Square size={14} /> Parar
                            </button>
                          ) : (
                            <button className="queue-btn" onClick={() => handleRemove(it.sessionId)} aria-label="Remover da lista">
                              <X size={14} />
                            </button>
                          )}
                        </div>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>

        </div>
      </div>
    </div>
  );
};
