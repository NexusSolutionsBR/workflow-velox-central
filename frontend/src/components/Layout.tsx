import React from 'react';
import { NavLink, Outlet, useNavigate } from 'react-router-dom';
import { LayoutDashboard, ShieldAlert, LogOut, Menu, Clock, History, FileText, FilePlus2 } from 'lucide-react';
import logoVelox from '../assets/logo-velox.png';
import './Layout.css';

const getUserRole = (): string | null => {
  try {
    const raw = localStorage.getItem('user');
    return raw ? (JSON.parse(raw).role ?? null) : null;
  } catch {
    return null;
  }
};

export const Layout: React.FC = () => {
  const navigate = useNavigate();
  const [isSidebarOpen, setIsSidebarOpen] = React.useState(false);
  const [pendingCount, setPendingCount] = React.useState(0);
  const isAdmin = getUserRole() === 'ADMIN';

  React.useEffect(() => {
    const fetchCount = async () => {
      try {
        const res = await fetch(`${import.meta.env.VITE_API_URL}/sessions/scheduled-syncs?status=PENDING`, {
          credentials: 'include',
        });
        if (res.status === 401) {
          localStorage.removeItem('user');
          window.location.href = '/login';
          return;
        }
        if (res.ok) {
          const data = await res.json();
          setPendingCount(
            typeof data?.total === 'number'
              ? data.total
              : Array.isArray(data) ? data.length : 0
          );
        }
      } catch {
        // silencioso
      }
    };
    fetchCount();
    const interval = setInterval(fetchCount, 30000);
    return () => clearInterval(interval);
  }, []);

  const handleLogout = async () => {
    try {
      await fetch(`${import.meta.env.VITE_API_URL}/auth/logout`, {
        method: 'POST',
        credentials: 'include',
      });
    } catch {
      // silencioso
    }
    localStorage.removeItem('user');
    navigate('/login');
  };

  const toggleSidebar = () => {
    setIsSidebarOpen(!isSidebarOpen);
  };

  return (
    <div className="layout-container">
      {/* Mobile toggle button */}
      <button className="mobile-toggle" onClick={toggleSidebar}>
        <Menu size={24} />
      </button>

      {/* Sidebar */}
      <aside className={`sidebar ${isSidebarOpen ? 'open' : ''}`}>
        <div className="sidebar-header">
          <div className="logo-container">
            <img src={logoVelox} alt="Velox" className="logo-img" />
          </div>
        </div>

        <nav className="sidebar-nav">
          <NavLink
            to="/dashboard"
            className={({ isActive }) => `nav-item ${isActive ? 'active' : ''}`}
            onClick={() => setIsSidebarOpen(false)}
          >
            <LayoutDashboard size={20} />
            <span>Dashboard</span>
          </NavLink>

          {isAdmin && (
            <NavLink
              to="/auditoria"
              className={({ isActive }) => `nav-item ${isActive ? 'active' : ''}`}
              onClick={() => setIsSidebarOpen(false)}
            >
              <ShieldAlert size={20} />
              <span>Auditoria</span>
            </NavLink>
          )}

          <NavLink
            to="/fichas"
            className={({ isActive }) => `nav-item ${isActive ? 'active' : ''}`}
            onClick={() => setIsSidebarOpen(false)}
          >
            <History size={20} />
            <span>Fichas</span>
          </NavLink>

          <NavLink
            to="/relatorio-ficha"
            className={({ isActive }) => `nav-item ${isActive ? 'active' : ''}`}
            onClick={() => setIsSidebarOpen(false)}
          >
            <FileText size={20} />
            <span>Relatório por Ficha</span>
          </NavLink>

          <NavLink
            to="/gerador-relatorios"
            className={({ isActive }) => `nav-item ${isActive ? 'active' : ''}`}
            onClick={() => setIsSidebarOpen(false)}
          >
            <FilePlus2 size={20} />
            <span>Gerador de Relatórios</span>
          </NavLink>

          <NavLink
            to="/tarefas-pendentes"
            className={({ isActive }) => `nav-item ${isActive ? 'active' : ''}`}
            onClick={() => setIsSidebarOpen(false)}
          >
            <Clock size={20} />
            <span>Tarefas Pendentes</span>
            {pendingCount > 0 && (
              <span className="nav-badge">{pendingCount}</span>
            )}
          </NavLink>
        </nav>

        <div className="sidebar-footer">
          <button className="logout-btn" onClick={handleLogout}>
            <LogOut size={20} />
            <span>Sair</span>
          </button>
        </div>
      </aside>

      {/* Main Content */}
      <main className="main-content">
        <Outlet />
      </main>

      {/* Overlay for mobile */}
      {isSidebarOpen && (
        <div className="sidebar-overlay" onClick={() => setIsSidebarOpen(false)} />
      )}
    </div>
  );
};
