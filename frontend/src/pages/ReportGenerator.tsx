import React, { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import {
  FilePlus2, ClipboardPaste, Sparkles, ImagePlus, FileDown, ArrowLeft, ArrowRight,
  Loader2, X, RotateCcw, Check, AlertTriangle, GripVertical, FolderOpen, CloudDownload,
} from 'lucide-react';
import api from '../api';
import './ReportGenerator.css';

interface CampoModelo { chave: string; rotulo: string }
interface SecaoModelo { titulo: string; campos: CampoModelo[] }
interface ModeloRelatorio {
  id: string;
  nome: string;
  descricao: string;
  exemploTexto: string;
  secoes: SecaoModelo[];
}
interface FotoItem {
  id: string;
  origem: 'upload' | 'drive';
  file?: File;      // origem "upload"
  driveId?: string; // origem "drive"
  nome: string;
  url: string;
  legenda: string;
  selecionada: boolean;
}
interface FotoDrive { id: string; nome: string; mimeType: string }
type Etapa = 1 | 2 | 3;
type Aviso = { tipo: 'erro' | 'aviso' | 'ok'; texto: string } | null;
type StatusDrive =
  | { estado: 'carregando' }
  | { estado: 'ok' | 'vazio' | 'erro'; texto: string; pasta?: string | null }
  | null;

const ETAPAS: { num: Etapa; titulo: string }[] = [
  { num: 1, titulo: 'Dados da Ficha' },
  { num: 2, titulo: 'Descrição da Ocorrência' },
  { num: 3, titulo: 'Fotos e Documento' },
];

const TIPOS_FOTO = ['image/jpeg', 'image/jpg', 'image/png'];

// crypto.randomUUID só existe em contexto seguro (https/localhost)
const novoId = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 9)}`;

const camposVazios = (modelo?: ModeloRelatorio): Record<string, string> =>
  Object.fromEntries((modelo?.secoes ?? []).flatMap(s => s.campos.map(c => [c.chave, ''])));

/** Mensagem do backend (`detail`), inclusive quando a resposta de erro veio como Blob. */
const mensagemErro = async (err: unknown, padrao: string): Promise<string> => {
  if (!axios.isAxiosError(err)) return padrao;
  const data = err.response?.data;
  if (data instanceof Blob) {
    try {
      return JSON.parse(await data.text())?.detail ?? padrao;
    } catch {
      return padrao;
    }
  }
  return typeof data?.detail === 'string' ? data.detail : padrao;
};

const nomeDoArquivo = (disposition: string | undefined, fallback: string): string => {
  if (!disposition) return fallback;
  const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  if (utf8) return decodeURIComponent(utf8[1]);
  const ascii = /filename="?([^";]+)"?/i.exec(disposition);
  return ascii ? ascii[1] : fallback;
};

const urlFotoDrive = (driveId: string, ficha: string) =>
  `${import.meta.env.VITE_API_URL}/gerador/drive/fotos/${encodeURIComponent(driveId)}?ficha=${encodeURIComponent(ficha)}`;

// Mensagens da barra de progresso da IA, pela porcentagem simulada
const FASES_IA: { ate: number; texto: string }[] = [
  { ate: 12, texto: 'Buscando as ocorrências da ficha no Center...' },
  { ate: 35, texto: 'Lendo e organizando as ocorrências...' },
  { ate: 70, texto: 'A IA está redigindo a descrição da ocorrência...' },
  { ate: 90, texto: 'Revisando o texto...' },
  { ate: 101, texto: 'Finalizando, quase pronto...' },
];

/**
 * Progresso simulado da geração com IA: o backend não informa o andamento, então a barra
 * avança sozinha em curva (rápida no começo, desacelerando) e para em 95% até a resposta
 * chegar; com `concluido`, completa 100%.
 */
const ProgressoIA: React.FC<{ concluido: boolean }> = ({ concluido }) => {
  const [segundos, setSegundos] = useState(0);

  useEffect(() => {
    if (concluido) return;
    const inicio = performance.now();
    const timer = window.setInterval(() => setSegundos((performance.now() - inicio) / 1000), 250);
    return () => window.clearInterval(timer);
  }, [concluido]);

  const pct = concluido ? 100 : 95 * (1 - Math.exp(-segundos / 9));
  const fase = concluido ? 'Texto pronto!' : (FASES_IA.find(f => pct < f.ate) ?? FASES_IA[FASES_IA.length - 1]).texto;

  return (
    <div className={`gr-progresso ${concluido ? 'concluido' : ''}`} role="status" aria-live="polite">
      <div className="gr-progresso-topo">
        <span>
          {concluido ? <Check size={16} /> : <Sparkles size={16} className="gr-progresso-icone" />}
          {fase}
        </span>
        <strong>{Math.floor(pct)}%</strong>
      </div>
      <div
        className="gr-progresso-trilho"
        role="progressbar"
        aria-label="Geração da descrição com IA"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.floor(pct)}
      >
        <div className="gr-progresso-barra" style={{ width: `${pct}%` }} />
      </div>
      {!concluido && (
        <p className="gr-progresso-rodape">
          {Math.floor(segundos)}s — costuma levar de 15 a 40 segundos. Você pode voltar à etapa 1 se precisar corrigir algo.
        </p>
      )}
    </div>
  );
};

export const ReportGenerator: React.FC = () => {
  const [modelos, setModelos] = useState<ModeloRelatorio[]>([]);
  const [modeloId, setModeloId] = useState('');
  const [etapa, setEtapa] = useState<Etapa>(1);

  const [ficha, setFicha] = useState('');
  const [textoFicha, setTextoFicha] = useState('');
  const [dados, setDados] = useState<Record<string, string>>({});
  const [resumo, setResumo] = useState('');
  const [fotos, setFotos] = useState<FotoItem[]>([]);

  const [carregando, setCarregando] = useState<'' | 'analisar' | 'resumo' | 'documento'>('');
  const [buscandoCenter, setBuscandoCenter] = useState(false);
  const [aviso, setAviso] = useState<Aviso>(null);
  const [statusDrive, setStatusDrive] = useState<StatusDrive>(null);
  const [arrastandoArquivo, setArrastandoArquivo] = useState(false);
  const [fotoArrastada, setFotoArrastada] = useState<string | null>(null);
  const [fotoAlvo, setFotoAlvo] = useState<string | null>(null);
  // Barra de progresso da IA: "execucao" reinicia a barra a cada geração; "concluindo" mostra 100% por um instante
  const [progressoIA, setProgressoIA] = useState<'off' | 'rodando' | 'concluindo'>('off');
  const [execucaoIA, setExecucaoIA] = useState(0);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const fotosRef = useRef<FotoItem[]>([]);
  // Evita repetir a mesma consulta: "modelo:ficha" já buscado no Center / ficha já buscada no Drive
  const centerBuscadoRef = useRef('');
  const driveBuscadoRef = useRef('');
  // Geração com IA: "modelo:ficha" já disparado automaticamente ao entrar na etapa 2, a requisição
  // vigente (respostas de uma geração antiga ou cancelada são descartadas) e como cancelá-la
  const resumoAutoRef = useRef('');
  const resumoReqRef = useRef(0);
  const resumoAbortRef = useRef<AbortController | null>(null);
  const progressoTimerRef = useRef<number | undefined>(undefined);

  useEffect(() => { fotosRef.current = fotos; }, [fotos]);

  // Ao sair da página: cancela a geração em andamento
  useEffect(() => () => {
    resumoAbortRef.current?.abort();
    window.clearTimeout(progressoTimerRef.current);
  }, []);

  const modelo = modelos.find(m => m.id === modeloId);

  useEffect(() => {
    api.get<ModeloRelatorio[]>('/gerador/modelos')
      .then(res => {
        setModelos(res.data);
        if (res.data.length) {
          setModeloId(res.data[0].id);
          setDados(camposVazios(res.data[0]));
        }
      })
      .catch(async err => setAviso({ tipo: 'erro', texto: await mensagemErro(err, 'Falha ao carregar os modelos de relatório.') }));
  }, []);

  // Libera as prévias das fotos enviadas do computador ao sair da página
  useEffect(() => () => fotosRef.current.forEach(f => {
    if (f.origem === 'upload') URL.revokeObjectURL(f.url);
  }), []);

  /** Preenche (só os campos vazios) com o que o Center já tem da ficha. */
  const buscarDadosCenter = async (numero: string, idModelo: string) => {
    const chave = `${idModelo}:${numero}`;
    if (!numero || !idModelo || centerBuscadoRef.current === chave) return;
    centerBuscadoRef.current = chave;
    setBuscandoCenter(true);
    try {
      const res = await api.get('/gerador/ficha', { params: { ficha: numero, modelo: idModelo } });
      const doCenter: Record<string, string> = res.data.dados ?? {};
      if (res.data.erro) {
        setAviso({ tipo: 'aviso', texto: `Não foi possível buscar a ficha no Center: ${res.data.erro}` });
        return;
      }
      // Só completa campos vazios: nunca sobrescreve o que veio do texto colado ou foi digitado
      setDados(prev => {
        const novo = { ...prev };
        for (const [k, v] of Object.entries(doCenter)) {
          if (!novo[k]?.trim() && v) novo[k] = v;
        }
        return novo;
      });
      const total = Object.keys(doCenter).length;
      if (total) {
        setAviso({ tipo: 'ok', texto: `Ficha ${numero}: ${total} campo(s) encontrados no Center e usados onde estavam vazios. Cole o texto da ficha para completar o restante.` });
      }
    } catch (err) {
      centerBuscadoRef.current = '';
      setAviso({ tipo: 'aviso', texto: await mensagemErro(err, 'Não foi possível buscar a ficha no Center.') });
    } finally {
      setBuscandoCenter(false);
    }
  };

  /** Fotos da pasta da ficha no Drive — chamado ao entrar na etapa 3, sem clique. */
  const carregarFotosDrive = async (numero: string) => {
    if (!numero || driveBuscadoRef.current === numero) return;
    driveBuscadoRef.current = numero;
    // Troca de ficha: descarta as fotos do Drive da ficha anterior
    setFotos(prev => prev.filter(f => f.origem === 'upload'));
    setStatusDrive({ estado: 'carregando' });
    try {
      const res = await api.get('/gerador/drive/fotos', { params: { ficha: numero } });
      if (driveBuscadoRef.current !== numero) return; // ficha mudou no meio do caminho
      const lista: FotoDrive[] = res.data.fotos ?? [];
      if (res.data.erro) {
        setStatusDrive({ estado: 'erro', texto: res.data.erro });
        return;
      }
      if (!lista.length) {
        setStatusDrive({
          estado: 'vazio',
          pasta: res.data.pasta,
          texto: res.data.pasta
            ? `A pasta da ficha ${numero} no Drive não tem fotos.`
            : `Nenhuma pasta da ficha ${numero} encontrada no Drive.`,
        });
        return;
      }
      const doDrive: FotoItem[] = lista.map(f => ({
        id: `drive-${f.id}`,
        origem: 'drive',
        driveId: f.id,
        nome: f.nome,
        url: urlFotoDrive(f.id, numero),
        legenda: '',
        selecionada: true,
      }));
      setFotos(prev => [...doDrive, ...prev.filter(f => f.origem === 'upload')]);
      setStatusDrive({
        estado: 'ok',
        pasta: res.data.pasta,
        texto: `${lista.length} foto(s) da ficha ${numero} carregada(s) do Drive, todas selecionadas. Desmarque as que não devem entrar no relatório.`,
      });
    } catch (err) {
      driveBuscadoRef.current = '';
      setStatusDrive({ estado: 'erro', texto: await mensagemErro(err, 'Falha ao buscar as fotos no Drive.') });
    }
  };

  const trocarModelo = (id: string) => {
    if (id === modeloId) return;
    const temDados = Object.values(dados).some(Boolean);
    if (temDados && !window.confirm('Trocar o modelo limpa os campos da ficha. Continuar?')) return;
    setModeloId(id);
    setDados(camposVazios(modelos.find(m => m.id === id)));
    setAviso(null);
    buscarDadosCenter(ficha.trim(), id);
  };

  const irPara = (n: Etapa) => {
    setAviso(null);
    if (n !== 2 && carregando === 'resumo') cancelarResumo();
    setEtapa(n);
    if (n >= 2) buscarDadosCenter(ficha.trim(), modeloId);
    if (n === 3) carregarFotosDrive(ficha.trim());
    // Etapa 2: começa a gerar sozinha, sem esperar o clique — uma vez por modelo+ficha e só se
    // ainda não há texto (voltar da etapa 3 não refaz nem apaga o que o operador revisou)
    const chave = `${modeloId}:${ficha.trim()}`;
    if (n === 2 && ficha.trim() && !resumo.trim() && resumoAutoRef.current !== chave) {
      resumoAutoRef.current = chave;
      gerarResumo(true);
    }
  };

  // ── Etapa 1: dados da ficha ──
  const analisarTexto = async () => {
    if (!textoFicha.trim()) {
      setAviso({ tipo: 'erro', texto: 'Cole o texto da ficha primeiro.' });
      return;
    }
    setCarregando('analisar');
    setAviso(null);
    try {
      const res = await api.post('/gerador/analisar', { modelo: modeloId, texto: textoFicha });
      const lidos: Record<string, string> = res.data.dados;
      // O texto colado prevalece; campos que ele não traz mantêm o que já havia (ex.: vindo do Center)
      setDados(prev => ({ ...prev, ...Object.fromEntries(Object.entries(lidos).filter(([, v]) => v)) }));
      const total = Object.keys(lidos).length;
      setAviso(res.data.encontrados
        ? { tipo: 'ok', texto: `${res.data.encontrados} de ${total} campos lidos do texto. Revise antes de avançar.` }
        : { tipo: 'aviso', texto: 'Nenhum campo reconhecido no texto colado. Preencha os campos manualmente.' });
    } catch (err) {
      setAviso({ tipo: 'erro', texto: await mensagemErro(err, 'Falha ao analisar o texto.') });
    } finally {
      setCarregando('');
    }
  };

  // ── Etapa 2: descrição com IA ──
  /** `automatico`: disparado ao entrar na etapa 2 (sem confirmação; numa falha, tenta de novo na próxima entrada). */
  const gerarResumo = async (automatico = false) => {
    const numero = ficha.trim();
    if (!numero) {
      setAviso({ tipo: 'erro', texto: 'Informe o número da ficha do Center.' });
      return;
    }
    if (!automatico && resumo.trim() && !window.confirm('Gerar o texto novamente substitui a descrição atual. Continuar?')) return;

    resumoAbortRef.current?.abort();
    const controle = new AbortController();
    resumoAbortRef.current = controle;
    const req = ++resumoReqRef.current;
    window.clearTimeout(progressoTimerRef.current);
    setExecucaoIA(n => n + 1);
    setProgressoIA('rodando');
    setCarregando('resumo');
    setAviso(null);

    let sucesso = false;
    try {
      const res = await api.post(
        '/gerador/resumo',
        { modelo: modeloId, ficha: numero, dados },
        { signal: controle.signal, timeout: 180000 },
      );
      if (req !== resumoReqRef.current) return; // substituída por outra geração ou cancelada
      if (res.data.status === 'warning') {
        setAviso({ tipo: 'aviso', texto: `${res.data.mensagem} Você pode escrever a descrição manualmente.` });
      } else {
        sucesso = true;
        setResumo(res.data.resumo);
        setAviso({ tipo: 'ok', texto: `Texto gerado a partir de ${res.data.totalOcorrencias} ocorrência(s). Revise antes de avançar.` });
      }
    } catch (err) {
      if (req !== resumoReqRef.current || axios.isCancel(err)) return;
      if (automatico) resumoAutoRef.current = '';
      setAviso({ tipo: 'erro', texto: await mensagemErro(err, 'Falha ao gerar o texto.') });
    } finally {
      if (req === resumoReqRef.current) {
        resumoAbortRef.current = null;
        setCarregando('');
        if (sucesso) {
          setProgressoIA('concluindo');
          progressoTimerRef.current = window.setTimeout(() => setProgressoIA('off'), 900);
        } else {
          setProgressoIA('off');
        }
      }
    }
  };

  /** Cancela a geração em andamento (botão Cancelar ou saída da etapa 2). */
  function cancelarResumo() {
    resumoAbortRef.current?.abort();
    resumoAbortRef.current = null;
    resumoReqRef.current++;
    resumoAutoRef.current = ''; // ao voltar à etapa 2, gera de novo
    setCarregando('');
    setProgressoIA('off');
  }

  // ── Etapa 3: fotos ──
  const adicionarArquivos = useCallback((files: FileList | File[]) => {
    const novas: FotoItem[] = [];
    let ignoradas = 0;
    for (const file of Array.from(files)) {
      if (!TIPOS_FOTO.includes(file.type)) {
        ignoradas++;
        continue;
      }
      novas.push({
        id: novoId(), origem: 'upload', file, nome: file.name,
        url: URL.createObjectURL(file), legenda: '', selecionada: true,
      });
    }
    if (novas.length) setFotos(prev => [...prev, ...novas]);
    setAviso(ignoradas
      ? { tipo: 'aviso', texto: `${ignoradas} arquivo(s) ignorado(s): use JPG ou PNG.` }
      : null);
  }, []);

  const atualizarFoto = (id: string, mudanca: Partial<FotoItem>) =>
    setFotos(prev => prev.map(f => (f.id === id ? { ...f, ...mudanca } : f)));

  const removerFoto = (id: string) => {
    setFotos(prev => {
      const alvo = prev.find(f => f.id === id);
      if (alvo?.origem === 'upload') URL.revokeObjectURL(alvo.url);
      return prev.filter(f => f.id !== id);
    });
  };

  const selecionarTodas = (selecionada: boolean) =>
    setFotos(prev => prev.map(f => ({ ...f, selecionada })));

  const moverFoto = (de: number, para: number) => {
    setFotos(prev => {
      if (para < 0 || para >= prev.length || de === para) return prev;
      const lista = [...prev];
      const [item] = lista.splice(de, 1);
      lista.splice(para, 0, item);
      return lista;
    });
  };

  const soltarFotoSobre = (alvoId: string) => {
    if (fotoArrastada && fotoArrastada !== alvoId) {
      moverFoto(fotos.findIndex(f => f.id === fotoArrastada), fotos.findIndex(f => f.id === alvoId));
    }
    setFotoArrastada(null);
    setFotoAlvo(null);
  };

  const gerarDocumento = async () => {
    if (!resumo.trim()) {
      setAviso({ tipo: 'erro', texto: 'Gere ou escreva a descrição da ocorrência na etapa 2.' });
      return;
    }
    const selecionadas = fotos.filter(f => f.selecionada);
    setCarregando('documento');
    setAviso(null);
    try {
      const form = new FormData();
      form.append('modelo', modeloId);
      form.append('dados', JSON.stringify(dados));
      form.append('resumo', resumo);
      form.append('ficha', ficha.trim());
      form.append('itens', JSON.stringify(selecionadas.map(f => (
        f.origem === 'drive'
          ? { origem: 'drive', id: f.driveId, legenda: f.legenda }
          : { origem: 'upload', legenda: f.legenda }
      ))));
      selecionadas.forEach(f => { if (f.origem === 'upload' && f.file) form.append('fotos', f.file); });

      const res = await api.post('/gerador/documento', form, { responseType: 'blob', timeout: 300000 });
      const nome = nomeDoArquivo(res.headers['content-disposition'], 'relatorio.docx');
      const url = URL.createObjectURL(res.data);
      const link = document.createElement('a');
      link.href = url;
      link.download = nome;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      setAviso({ tipo: 'ok', texto: `Documento gerado: ${nome}` });
    } catch (err) {
      setAviso({ tipo: 'erro', texto: await mensagemErro(err, 'Falha ao gerar o documento.') });
    } finally {
      setCarregando('');
    }
  };

  const novoRelatorio = () => {
    if (!window.confirm('Começar um novo relatório? Os dados, a descrição e as fotos atuais serão descartados.')) return;
    fotos.forEach(f => { if (f.origem === 'upload') URL.revokeObjectURL(f.url); });
    setFotos([]);
    setTextoFicha('');
    setDados(camposVazios(modelo));
    setFicha('');
    setResumo('');
    setStatusDrive(null);
    centerBuscadoRef.current = '';
    driveBuscadoRef.current = '';
    resumoAutoRef.current = '';
    irPara(1);
  };

  const ocupado = carregando !== '';
  const totalSelecionadas = fotos.filter(f => f.selecionada).length;
  // Número de cada foto no documento (só as selecionadas contam)
  const numeroNoDocumento = new Map<string, number>();
  fotos.filter(f => f.selecionada).forEach((f, i) => numeroNoDocumento.set(f.id, i + 1));

  const campoFicha = (id: string) => (
    <div className="input-group gr-ficha-input">
      <label htmlFor={id}>
        Número da ficha (Center)
        {buscandoCenter && <Loader2 size={13} className="spin" aria-label="Buscando no Center" />}
      </label>
      <input
        id={id}
        className="input-control"
        placeholder="Ex: 85741"
        value={ficha}
        onChange={e => setFicha(e.target.value)}
        onBlur={() => buscarDadosCenter(ficha.trim(), modeloId)}
        onKeyDown={e => { if (e.key === 'Enter') buscarDadosCenter(ficha.trim(), modeloId); }}
      />
    </div>
  );

  return (
    <div className="gr-container">
      <div className="gr-header">
        <div className="gr-header-title">
          <FilePlus2 size={28} className="gr-header-icon" />
          <div>
            <h1>Gerador de Relatórios</h1>
            <p className="gr-subtitle">
              Monte o relatório do cliente com os dados da ficha, a descrição gerada por IA e os registros fotográficos.
            </p>
          </div>
        </div>
        <button className="btn gr-btn-ghost" onClick={novoRelatorio} disabled={ocupado}>
          <RotateCcw size={16} /> Novo relatório
        </button>
      </div>

      <ol className="gr-stepper">
        {ETAPAS.map(({ num, titulo }) => {
          const estado = num === etapa ? 'active' : num < etapa ? 'completed' : '';
          return (
            <li key={num} className={`gr-step ${estado}`}>
              <span className="gr-step-circle">{num < etapa ? <Check size={14} /> : num}</span>
              <span className="gr-step-label">{titulo}</span>
            </li>
          );
        })}
      </ol>

      {aviso && (
        <div className={`gr-aviso ${aviso.tipo}`} role={aviso.tipo === 'erro' ? 'alert' : 'status'}>
          {aviso.tipo === 'ok' ? <Check size={16} /> : <AlertTriangle size={16} />}
          <span>{aviso.texto}</span>
        </div>
      )}

      {etapa === 1 && (
        <section className="glass-panel card gr-card">
          <h2 className="card-title"><ClipboardPaste size={20} /> 1. Dados da ficha</h2>

          {modelos.length > 0 && (
            <div className="gr-modelos" role="radiogroup" aria-label="Modelo do relatório">
              {modelos.map(m => (
                <button
                  key={m.id}
                  type="button"
                  role="radio"
                  aria-checked={m.id === modeloId}
                  className={`gr-modelo ${m.id === modeloId ? 'selected' : ''}`}
                  onClick={() => trocarModelo(m.id)}
                  disabled={ocupado}
                >
                  <strong>{m.nome}</strong>
                  <span>{m.descricao}</span>
                </button>
              ))}
            </div>
          )}

          {campoFicha('gr-ficha-1')}

          <div className="input-group">
            <label htmlFor="gr-texto-ficha">Cole o texto da primeira página da ficha</label>
            <textarea
              id="gr-texto-ficha"
              className="input-control gr-textarea"
              placeholder={modelo?.exemploTexto}
              value={textoFicha}
              onChange={e => setTextoFicha(e.target.value)}
            />
          </div>
          <div className="actions-row gr-actions">
            <button className="btn btn-primary" onClick={analisarTexto} disabled={ocupado || !modelo}>
              {carregando === 'analisar' ? <Loader2 size={18} className="spin" /> : <ClipboardPaste size={18} />}
              Analisar dados
            </button>
            <button className="btn btn-primary" onClick={() => irPara(2)} disabled={ocupado || !modelo}>
              Avançar <ArrowRight size={18} />
            </button>
          </div>

          {modelo?.secoes.map(secao => (
            <fieldset key={secao.titulo} className="gr-secao">
              <legend>{secao.titulo}</legend>
              <div className="gr-campos">
                {secao.campos.map(campo => (
                  <div key={campo.chave} className="input-group">
                    <label htmlFor={`gr-campo-${campo.chave}`}>{campo.rotulo}</label>
                    <input
                      id={`gr-campo-${campo.chave}`}
                      className="input-control"
                      value={dados[campo.chave] ?? ''}
                      onChange={e => setDados(prev => ({ ...prev, [campo.chave]: e.target.value }))}
                    />
                  </div>
                ))}
              </div>
            </fieldset>
          ))}
        </section>
      )}

      {etapa === 2 && (
        <section className="glass-panel card gr-card">
          <h2 className="card-title"><Sparkles size={20} /> 2. Descrição da ocorrência</h2>
          <p className="gr-help">
            As ocorrências registradas no Center para a ficha são enviadas à IA, que escreve o texto corrido.
            A geração começa sozinha ao chegar nesta etapa.
          </p>

          <div className="gr-ficha-row">
            {campoFicha('gr-ficha-2')}
            {carregando === 'resumo' ? (
              <button className="btn gr-btn-ghost" onClick={cancelarResumo}>
                <X size={18} /> Cancelar
              </button>
            ) : (
              <button className="btn btn-primary" onClick={() => gerarResumo()} disabled={ocupado || !ficha.trim()}>
                <Sparkles size={18} />
                {resumo.trim() ? 'Gerar novamente' : 'Gerar com IA'}
              </button>
            )}
          </div>

          {progressoIA !== 'off' && <ProgressoIA key={execucaoIA} concluido={progressoIA === 'concluindo'} />}

          <div className="input-group">
            <label htmlFor="gr-resumo">Texto do relatório (revise e ajuste; vai para o documento exatamente como está)</label>
            <textarea
              id="gr-resumo"
              className="input-control gr-textarea gr-textarea-tall"
              placeholder={carregando === 'resumo'
                ? 'A descrição aparece aqui assim que a IA terminar...'
                : 'O texto gerado aparece aqui. Separe os parágrafos com uma linha em branco.'}
              value={resumo}
              onChange={e => setResumo(e.target.value)}
              readOnly={carregando === 'resumo'}
            />
          </div>

          <div className="gr-nav">
            <button className="btn gr-btn-ghost" onClick={() => irPara(1)} disabled={ocupado && carregando !== 'resumo'}>
              <ArrowLeft size={18} /> Voltar
            </button>
            <button className="btn btn-primary" onClick={() => irPara(3)} disabled={ocupado || !resumo.trim()}>
              Avançar <ArrowRight size={18} />
            </button>
          </div>
        </section>
      )}

      {etapa === 3 && (
        <section className="glass-panel card gr-card">
          <h2 className="card-title"><ImagePlus size={20} /> 3. Fotos e documento</h2>
          <p className="gr-help">
            As fotos da pasta da ficha no Drive entram automaticamente. Desmarque as que não quer, ajuste a ordem
            arrastando e escreva as legendas (opcional). No documento elas saem em pares.
          </p>

          {!ficha.trim() && (
            <div className="gr-drive-status vazio">
              <AlertTriangle size={16} />
              <span>Informe o número da ficha (etapa 1) para trazer as fotos do Drive.</span>
            </div>
          )}
          {statusDrive && (
            <div className={`gr-drive-status ${statusDrive.estado}`} role="status">
              {statusDrive.estado === 'carregando'
                ? <Loader2 size={16} className="spin" />
                : statusDrive.estado === 'ok' ? <CloudDownload size={16} /> : <AlertTriangle size={16} />}
              <span>{statusDrive.estado === 'carregando' ? 'Buscando as fotos da ficha no Drive...' : statusDrive.texto}</span>
              {statusDrive.estado !== 'carregando' && statusDrive.pasta && (
                <a href={statusDrive.pasta} target="_blank" rel="noopener noreferrer">
                  <FolderOpen size={14} /> Abrir pasta
                </a>
              )}
            </div>
          )}

          {fotos.length > 0 && (
            <>
              <div className="gr-fotos-toolbar">
                <span>{totalSelecionadas} de {fotos.length} foto(s) no relatório</span>
                <div>
                  <button type="button" onClick={() => selecionarTodas(true)}>Marcar todas</button>
                  <button type="button" onClick={() => selecionarTodas(false)}>Desmarcar todas</button>
                </div>
              </div>
              <ul className="gr-fotos">
                {fotos.map((foto, index) => {
                  const numero = numeroNoDocumento.get(foto.id);
                  return (
                    <li
                      key={foto.id}
                      className={[
                        'gr-foto',
                        foto.selecionada ? '' : 'desmarcada',
                        fotoArrastada === foto.id ? 'dragging' : '',
                        fotoAlvo === foto.id ? 'drag-over' : '',
                      ].join(' ')}
                      draggable
                      onDragStart={e => {
                        e.dataTransfer.effectAllowed = 'move';
                        setFotoArrastada(foto.id);
                      }}
                      onDragEnd={() => { setFotoArrastada(null); setFotoAlvo(null); }}
                      onDragOver={e => {
                        if (!fotoArrastada) return;
                        e.preventDefault();
                        setFotoAlvo(foto.id);
                      }}
                      onDragLeave={() => setFotoAlvo(prev => (prev === foto.id ? null : prev))}
                      onDrop={e => {
                        if (!fotoArrastada) return;
                        e.preventDefault();
                        soltarFotoSobre(foto.id);
                      }}
                    >
                      <div className="gr-foto-thumb">
                        <img src={foto.url} alt={foto.nome} loading="lazy" />
                        <label className="gr-foto-check" title={foto.selecionada ? 'Tirar do relatório' : 'Incluir no relatório'}>
                          <input
                            type="checkbox"
                            checked={foto.selecionada}
                            onChange={e => atualizarFoto(foto.id, { selecionada: e.target.checked })}
                            aria-label={`Incluir ${foto.nome} no relatório`}
                          />
                          {numero ?? '—'}
                        </label>
                        <span className={`gr-foto-origem ${foto.origem}`}>{foto.origem === 'drive' ? 'Drive' : 'Enviada'}</span>
                        <GripVertical size={16} className="gr-foto-grip" />
                        {foto.origem === 'upload' && (
                          <button
                            type="button"
                            className="gr-foto-remove"
                            title="Remover foto"
                            aria-label={`Remover ${foto.nome}`}
                            onClick={() => removerFoto(foto.id)}
                          >
                            <X size={14} />
                          </button>
                        )}
                      </div>
                      <input
                        className="input-control gr-foto-legenda"
                        placeholder="Legenda (ex: preservação)"
                        aria-label={`Legenda de ${foto.nome}`}
                        value={foto.legenda}
                        disabled={!foto.selecionada}
                        onChange={e => atualizarFoto(foto.id, { legenda: e.target.value })}
                      />
                      <div className="gr-foto-mover">
                        <button
                          type="button"
                          aria-label={`Mover ${foto.nome} para trás`}
                          onClick={() => moverFoto(index, index - 1)}
                          disabled={index === 0}
                        >
                          <ArrowLeft size={14} />
                        </button>
                        <button
                          type="button"
                          aria-label={`Mover ${foto.nome} para frente`}
                          onClick={() => moverFoto(index, index + 1)}
                          disabled={index === fotos.length - 1}
                        >
                          <ArrowRight size={14} />
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            </>
          )}

          <div
            className={`gr-upload ${arrastandoArquivo ? 'dragover' : ''}`}
            role="button"
            tabIndex={0}
            onClick={() => fileInputRef.current?.click()}
            onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') fileInputRef.current?.click(); }}
            onDragOver={e => {
              if (!e.dataTransfer.types.includes('Files')) return;
              e.preventDefault();
              setArrastandoArquivo(true);
            }}
            onDragLeave={() => setArrastandoArquivo(false)}
            onDrop={e => {
              if (!e.dataTransfer.files.length) return;
              e.preventDefault();
              setArrastandoArquivo(false);
              adicionarArquivos(e.dataTransfer.files);
            }}
          >
            <ImagePlus size={28} />
            <p>Adicionar outras fotos do computador</p>
            <span>Clique ou arraste aqui — JPG ou PNG</span>
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept="image/jpeg,image/png"
              hidden
              onChange={e => {
                if (e.target.files) adicionarArquivos(e.target.files);
                e.target.value = '';
              }}
            />
          </div>


          <div className="gr-nav">
            <button className="btn gr-btn-ghost" onClick={() => irPara(2)} disabled={ocupado}>
              <ArrowLeft size={18} /> Voltar
            </button>
            <button
              className="btn btn-accent"
              onClick={gerarDocumento}
              disabled={ocupado || statusDrive?.estado === 'carregando'}
            >
              {carregando === 'documento' ? <Loader2 size={18} className="spin" /> : <FileDown size={18} />}
              {carregando === 'documento'
                ? 'Gerando documento...'
                : `Gerar DOCX (${totalSelecionadas} foto${totalSelecionadas === 1 ? '' : 's'})`}
            </button>
          </div>
        </section>
      )}
    </div>
  );
};
