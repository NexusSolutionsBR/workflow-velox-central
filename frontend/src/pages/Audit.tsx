import { useState, useEffect, useCallback, Fragment } from 'react';
import api from '../api';
import { RefreshCw, Search, ChevronDown, ChevronUp, ChevronLeft, ChevronRight, AlertCircle, FileText } from 'lucide-react';
import './Audit.css';

interface AuditLog {
  id: string;
  user_id: string | null;
  user_name: string | null;
  action: string;
  endpoint: string | null;
  session_id: string | null;
  ficha: string | null;
  status: string;
  error: string | null;
  ip: string | null;
  payload: any | null;
  created_at: string;
}

const PER_PAGE = 50;

// Rótulos dos detalhes gravados pelos endpoints (app/core/audit.py → anotar)
const ROTULOS_DETALHE: Record<string, string> = {
  email: 'E-mail digitado',
  modelo: 'Modelo',
  fotos: 'Fotos',
};

export const Audit = () => {
  const [logs, setLogs] = useState<AuditLog[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [searchTerm, setSearchTerm] = useState('');
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [pages, setPages] = useState(1);

  const fetchLogs = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const params: Record<string, string | number> = { page, per_page: PER_PAGE };
      if (search) params.search = search;
      const res = await api.get('/audit', { params });
      setLogs(res.data.data || []);
      setTotal(res.data.total ?? 0);
      setPages(res.data.pages ?? 1);
      if (res.data.page && res.data.page !== page) setPage(res.data.page);
    } catch (e: any) {
      setError(e.response?.data?.detail || 'Erro ao carregar logs de auditoria');
    } finally {
      setLoading(false);
    }
  }, [page, search]);

  useEffect(() => {
    fetchLogs();
  }, [fetchLogs]);

  // Busca no servidor (todas as páginas), com espera curta enquanto digita.
  useEffect(() => {
    const t = setTimeout(() => {
      const term = searchTerm.trim();
      if (term !== search) {
        setSearch(term);
        setPage(1);
      }
    }, 400);
    return () => clearTimeout(t);
  }, [searchTerm, search]);

  const goToPage = (p: number) => {
    setExpandedId(null);
    setPage(Math.min(Math.max(1, p), pages));
  };

  const toggleExpand = (id: string) => {
    setExpandedId(expandedId === id ? null : id);
  };

  const getStatusBadgeClass = (status: string) => {
    if (status === 'SUCCESS' || status === 'COMPLETED') return 'badge-success';
    if (status === 'ERROR' || status === 'FATAL') return 'badge-error';
    if (status === 'PENDING' || status === 'PROCESSING') return 'badge-warning';
    return 'badge-info';
  };

  const formatDate = (dateString: string) => {
    try {
      const date = new Date(dateString);
      return new Intl.DateTimeFormat('pt-BR', {
        day: '2-digit',
        month: '2-digit',
        year: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit'
      }).format(date);
    } catch {
      return dateString;
    }
  };


  return (
    <div className="audit-container">
      <div className="audit-header">
        <div>
          <h1 className="page-title">Auditoria de Logs</h1>
          <p className="page-subtitle">
            Acompanhe as operações, resumos e possíveis falhas na API
            {total > 0 && ` · ${total} registro${total !== 1 ? 's' : ''}`}
          </p>
        </div>
        <button className="btn btn-primary" onClick={fetchLogs} disabled={loading}>
          <RefreshCw size={18} className={loading ? 'spin' : ''} />
          Atualizar
        </button>
      </div>

      <div className="glass-panel audit-panel">
        <div className="audit-controls">
          <div className="search-box">
            <Search size={18} className="search-icon" />
            <input 
              type="text" 
              placeholder="Buscar por ficha, operador, sessão ou ação..."
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
              className="search-input"
            />
          </div>
        </div>

        {error && (
          <div className="error-alert">
            <AlertCircle size={20} />
            {error}
          </div>
        )}

        <div className="table-responsive">
          <table className="audit-table">
            <thead>
              <tr>
                <th>Data/Hora</th>
                <th>Operador</th>
                <th>Ficha</th>
                <th>Sessão</th>
                <th>Ação</th>
                <th>Status</th>
                <th>Ações</th>
              </tr>
            </thead>
            <tbody>
              {loading && logs.length === 0 ? (
                <tr>
                  <td colSpan={7} className="text-center py-8">Carregando logs...</td>
                </tr>
              ) : logs.length === 0 ? (
                <tr>
                  <td colSpan={7} className="text-center py-8">Nenhum log encontrado.</td>
                </tr>
              ) : (
                logs.map(log => (
                  <Fragment key={log.id}>
                    <tr className={`audit-row ${expandedId === log.id ? 'expanded' : ''}`} onClick={() => toggleExpand(log.id)}>
                      <td>{formatDate(log.created_at)}</td>
                      <td>{log.user_name || 'Não autenticado'}</td>
                      <td className="font-mono">{log.ficha || '-'}</td>
                      <td className="font-mono" title={log.session_id || ''}>
                        {log.session_id ? log.session_id.substring(0, 8) + '...' : '-'}
                      </td>
                      <td>{log.action}</td>
                      <td>
                        <span className={`status-badge ${getStatusBadgeClass(log.status)}`}>
                          {log.status}
                        </span>
                      </td>
                      <td>
                        <button className="btn-icon" onClick={(e) => { e.stopPropagation(); toggleExpand(log.id); }}>
                          {expandedId === log.id ? <ChevronUp size={20} /> : <ChevronDown size={20} />}
                        </button>
                      </td>
                    </tr>
                    {expandedId === log.id && (
                      <tr className="audit-details-row">
                        <td colSpan={7}>
                          <div className="audit-details">
                            <div className="details-grid">
                              {log.error && (
                                <div className="detail-section error">
                                  <h4><AlertCircle size={16} /> Erro</h4>
                                  <pre>{log.error}</pre>
                                </div>
                              )}
                              
                              <div className="detail-section">
                                <h4><FileText size={16} /> Detalhes da Requisição</h4>
                                <ul>
                                  {log.payload && typeof log.payload === 'object' && !Array.isArray(log.payload) &&
                                    Object.entries(log.payload).map(([chave, valor]) => (
                                      <li key={chave}><strong>{ROTULOS_DETALHE[chave] ?? chave}:</strong> {String(valor)}</li>
                                    ))}
                                  <li><strong>IP:</strong> {log.ip || '-'}</li>
                                  <li><strong>Requisição:</strong> {log.endpoint || '-'}</li>
                                  <li><strong>Sessão completa:</strong> {log.session_id || '-'}</li>
                                  <li><strong>Usuário ID:</strong> {log.user_id || '-'}</li>
                                </ul>
                              </div>

                              {log.payload && (typeof log.payload !== 'object' || Array.isArray(log.payload)) && (
                                <div className="detail-section full-width">
                                  <h4>Payload / Dados</h4>
                                  <pre className="json-pre">{JSON.stringify(log.payload, null, 2)}</pre>
                                </div>
                              )}
                            </div>
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))
              )}
            </tbody>
          </table>
        </div>

        {pages > 1 && (
          <div className="pagination audit-pagination">
            <button className="page-btn" onClick={() => goToPage(1)} disabled={page === 1 || loading} title="Primeira página">
              «
            </button>
            <button className="page-btn" onClick={() => goToPage(page - 1)} disabled={page === 1 || loading} title="Página anterior">
              <ChevronLeft size={16} />
            </button>
            <span className="page-info">Página {page} de {pages}</span>
            <button className="page-btn" onClick={() => goToPage(page + 1)} disabled={page === pages || loading} title="Próxima página">
              <ChevronRight size={16} />
            </button>
            <button className="page-btn" onClick={() => goToPage(pages)} disabled={page === pages || loading} title="Última página">
              »
            </button>
          </div>
        )}
      </div>
    </div>
  );
};
