import AgentMode from "./AgentMode";
import { useState, useEffect, useCallback, useRef } from "react";
import Sidebar from "../components/Sidebar";
import Header from "../components/Header";
import ChatArea from "../components/ChatArea";
import ChatHistoryPage from "../components/ChatHistoryPage";
import SettingsPage from "../components/SettingsPage";
import EmailComposer from "../components/EmailComposer";
import CalendarComposer from "../components/CalendarComposer";
import UrlSummarizer from "../components/UrlSummarizer";
import ConnectionStatus from "../components/ConnectionStatus";
import DocumentsPage from "../components/DocumentsPage";
import LandingPage from "./LandingPage";
import PricingPage from "./PricingPage";
import PaymentStatusPage from "./PaymentStatusPage";
import AdminDashboard from "./AdminDashboard";
import LegalPages from "./LegalPages";
import AuthModal from "../components/AuthModal";

import {
  signInWithPopup,
  signInWithEmailAndPassword,
  createUserWithEmailAndPassword,
  sendEmailVerification,
  sendPasswordResetEmail,
  signOut,
  onAuthStateChanged,
} from "firebase/auth";
import { auth, provider } from "../firebase";
import { useTheme } from "../context/useTheme";
import API from "../services/api";
import { startKeepAlive, stopKeepAlive } from "../services/keepAlive";
import { AlertCircle, Sparkles } from "lucide-react";

import { PAGE_PATHS, resolveLegalTab, resolvePageFromLocation } from "../services/workspaceRoutes";

export default function Home() {
  const { theme } = useTheme();
  const [isSidebarOpen, setIsSidebarOpen] = useState(false);
  const [selectedAgent, setSelectedAgent] = useState("study");
  const [showAuthModal, setShowAuthModal] = useState(false);
  const [authModalMode, setAuthModalMode] = useState("login");

  // Authentication & State Machine
  const isDevGuest = (import.meta.env.VITE_DEV_GUEST || "").toString().toLowerCase() === "true";
  const [authLoading, setAuthLoading] = useState(!isDevGuest);
  const [user, setUser] = useState(
    isDevGuest ? { email: "guest@local", displayName: "Guest", photoURL: null } : null
  );
  const [profile, setProfile] = useState(null);

  // Background AI Cluster Availability (non-blocking)
  const [aiStatus, setAiStatus] = useState("checking"); // "ready" | "warming_up" | "degraded" | "checking"
  const [backendMessage, setBackendMessage] = useState("");

  // Determine initial page based on URL and sync history
  const [currentPage, setCurrentPageState] = useState(() => resolvePageFromLocation(window.location));
  const [legalTab, setLegalTab] = useState(() => resolveLegalTab(window.location.pathname));

  const setCurrentPage = useCallback((page, { replace = false } = {}) => {
    const targetPage = Object.hasOwn(PAGE_PATHS, page) ? page : "chat";
    setCurrentPageState(targetPage);
    const targetPath = PAGE_PATHS[targetPage];
    const currentPath = window.location.pathname.replace(/\/+$/, "") || "/";
    if (currentPath !== targetPath || window.location.search) {
      const nextUrl = targetPath;
      if (replace) window.history.replaceState({ page: targetPage }, "", nextUrl);
      else window.history.pushState({ page: targetPage }, "", nextUrl);
    }
  }, []);

  useEffect(() => {
    const onPopState = () => {
      const page = resolvePageFromLocation(window.location);
      if (page === "legal") setLegalTab(resolveLegalTab(window.location.pathname));
      setCurrentPageState(page);
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  const initialWorkspaceId = "workspace-default";
  const [chats, setChats] = useState([
    { id: initialWorkspaceId, title: "New Workspace", messages: [] },
  ]);
  const [activeChatId, setActiveChatId] = useState(initialWorkspaceId);
  const workspaceTouched = useRef(false);

  const [usage, setUsage] = useState({
    messages_used: 0,
    messages_limit: 10,
    documents_used: 0,
    documents_limit: 2,
    quota_reached: false,
    plan: "FREE",
    days_remaining: 0,
    is_premium: false,
  });

  const isPro = usage.is_premium || ["ASTRA_7_DAY", "SIMHA_7_DAY", "monthly", "yearly", "pro"].includes(usage.plan);
  const daysRemaining = usage.days_remaining || 0;

  const fetchUsage = useCallback(async (email) => {
    if (!email) return;
    try {
      const r = await API.get(`/user-usage/${encodeURIComponent(email)}`);
      setUsage(r.data);
    } catch {
      try {
        const fallback = await API.get(`/user-credits/${encodeURIComponent(email)}`);
        setUsage(fallback.data);
      } catch {
        // Non-blocking
      }
    }
  }, []);

  // Background, non-blocking cluster warmup and chat synchronization
  const initBackendAndChats = useCallback(
    async (email) => {
      if (!email) return;

      // 1. Check AI Cluster health (fast non-blocking ping)
      try {
        await API.get("/ping", { timeout: 6000 });
        setAiStatus("ready");
        setBackendMessage("");
      } catch {
        // Server is spinning up (Render cold-start) or slow
        setAiStatus("warming_up");
        setBackendMessage("Simha AI inference cluster is warming up (cloud cold-start ~30s). Workspaces are ready.");

        // Re-check once in background after a brief delay
        setTimeout(() => {
          API.get("/ping", { timeout: 15000 })
            .then(() => {
              setAiStatus("ready");
              setBackendMessage("");
            })
            .catch(() => {
              setAiStatus("degraded");
              setBackendMessage("AI inference is temporarily unreachable. You can continue using your account.");
            });
        }, 6000);
      }

      // 2. Fetch server chats in background
      try {
        const r = await API.get(`/get-chats/${encodeURIComponent(email)}`, { timeout: 12000 });
        if (auth.currentUser?.email === email && r.data && r.data.length > 0) {
          const preserveActive = workspaceTouched.current;
          setChats((current) => {
            if (!preserveActive) return r.data;
            const saved = new Set(r.data.map((chat) => chat.id));
            return [...current, ...r.data.filter((chat) => !current.some((item) => item.id === chat.id))]
              .filter((chat) => saved.has(chat.id) || chat.id !== initialWorkspaceId || chat.messages?.length);
          });
          setActiveChatId((prev) => preserveActive || r.data.some((c) => c.id === prev) ? prev : r.data[0].id);
        }
      } catch (err) {
        console.warn("[Chats] Background load notice:", err?.message);
      }

      // 3. Fetch usage quotas
      fetchUsage(email);
    },
    [fetchUsage]
  );

  const createNewChat = () => {
    // The first canonical stream creates the saved chat. Do not race the composer
    // by replacing a local ID with a separate /create-chat request.
    workspaceTouched.current = true;
    const fallbackId = `workspace-${globalThis.crypto.randomUUID()}`;
    const localNewChat = { id: fallbackId, title: "New Workspace", messages: [] };
    setChats((p) => [localNewChat, ...p]);
    setActiveChatId(fallbackId);
    setCurrentPage("chat");
    if (window.innerWidth < 1024) setIsSidebarOpen(false);
  };

  const adoptSavedChat = (previousId, savedId) => {
    setChats((previous) => {
      const local = previous.find((chat) => chat.id === previousId);
      if (!local) return previous;
      return previous.filter((chat) => chat.id !== savedId)
        .map((chat) => chat.id === previousId ? { ...chat, id: savedId } : chat);
    });
    setActiveChatId((id) => id === previousId ? savedId : id);
  };

  // Firebase Auth State Observer
  useEffect(() => {
    if (isDevGuest) return;

    const unsub = onAuthStateChanged(auth, async (u) => {
      if (u && !u.emailVerified) {
        setUser(null);
        setProfile(null);
        setAuthLoading(false);
        return;
      }
      if (u) {
        setUser(u);
        setAuthLoading(false);
        setShowAuthModal(false);

        // Baseline profile populated from Firebase immediately
        setProfile({
          nickname: u.displayName || "Simha User",
          email: u.email,
          avatar: u.photoURL,
          is_admin: false,
        });

        // Establish backend session with Firebase ID token (non-blocking)
        try {
          API.post("/api/auth/session", {
            name: u.displayName,
            avatar: u.photoURL,
          })
            .then((res) => {
              if (auth.currentUser?.uid === u.uid && res.data?.user) {
                setProfile((prev) => ({
                  ...prev,
                  ...res.data.user,
                  nickname: res.data.user.name || prev?.nickname || "Simha User",
                }));
              }
            })
            .catch((sessionErr) => {
              console.warn("[Auth] Session sync notice:", sessionErr?.message);
            });
        } catch (tokErr) {
          console.warn("[Auth] ID token acquisition notice:", tokErr);
        }

        // Background synchronization
        initBackendAndChats(u.email);
        startKeepAlive();
      } else {
        stopKeepAlive();
        setUser(null);
        setProfile(null);
        workspaceTouched.current = false;
        setChats([{ id: initialWorkspaceId, title: "New Workspace", messages: [] }]);
        setActiveChatId(initialWorkspaceId);
        setAuthLoading(false);
      }
    });

    return () => unsub();
  }, [isDevGuest, initBackendAndChats]);

  // Periodic usage polling when signed in
  useEffect(() => {
    if (user?.email) {
      const i = setInterval(() => fetchUsage(user.email), 30000);
      return () => clearInterval(i);
    }
  }, [user, fetchUsage]);

  const handleGoogleLogin = async () => {
    try {
      await signInWithPopup(auth, provider);
    } catch (e) {
      console.error("Google login failed:", e);
      throw e; // Pass to AuthModal for friendly error banner
    }
  };

  const handleEmailLogin = async (email, password) => {
    const { user } = await signInWithEmailAndPassword(auth, email.trim(), password);
    if (!user.emailVerified) {
      await signOut(auth);
      throw new Error("Verify your email before signing in.");
    }
  };

  const handleEmailSignup = async (email, password) => {
    const { user } = await createUserWithEmailAndPassword(auth, email.trim(), password);
    await sendEmailVerification(user);
    await signOut(auth);
  };

  const handlePasswordReset = async (email) => {
    await sendPasswordResetEmail(auth, email.trim());
  };

  const handleLogout = async () => {
    await signOut(auth);
    setChats([{ id: initialWorkspaceId, title: "New Workspace", messages: [] }]);
    setActiveChatId(initialWorkspaceId);
    setProfile(null);
    setCurrentPage("chat");
  };

  const activeChat = chats.find((c) => c.id === activeChatId) || chats[0];

  // 1. FAST INITIAL SPLASH (only while Firebase reads cached auth token from storage)
  if (authLoading) {
    return (
      <div className="fixed inset-0 flex flex-col items-center justify-center bg-[var(--bg)] text-[var(--text)]">
        <div className="w-12 h-12 rounded-2xl bg-[var(--primary-glow)] border border-[var(--border)] flex items-center justify-center mx-auto mb-4 text-[var(--primary)] animate-pulse">
          <Sparkles size={24} />
        </div>
        <p className="text-xs font-semibold tracking-wide text-[var(--text)]">Initializing Simha AI...</p>
      </div>
    );
  }

  // 2. PUBLIC LANDING PAGE (Unauthenticated visitors)
  if (!user) {
    if (currentPage === "legal") {
      return (
        <div className="h-screen flex flex-col bg-[var(--bg)] text-[var(--text)]">
          <LegalPages key={legalTab} initialTab={legalTab} onBack={() => setCurrentPage("chat")} />
        </div>
      );
    }
    const openSignIn = () => {
      setAuthModalMode("login");
      setShowAuthModal(true);
    };
    return (
      <>
        {currentPage === "pricing" ? (
          <PricingPage
            onBack={() => setCurrentPage("chat")}
            onLegal={(tab) => { setLegalTab(tab); setCurrentPage("legal"); }}
            onSignIn={openSignIn}
          />
        ) : currentPage === "payment_status" ? (
          <main className="min-h-screen flex flex-col items-center justify-center gap-4 bg-[var(--bg)] text-[var(--text)] p-6 text-center">
            <h1 className="text-xl font-bold">Check your payment status</h1>
            <p>Sign in with the account you used for this payment.</p>
            <button className="btn-simha" onClick={openSignIn}>Sign in to continue</button>
          </main>
        ) : (
          <LandingPage
            onStartFree={openSignIn}
            onGetPass={() => setCurrentPage("pricing")}
            onOpenLegal={(tab) => { setLegalTab(tab); setCurrentPage("legal"); }}
          />
        )}
        {showAuthModal && (
          <AuthModal
            mode={authModalMode}
            setMode={setAuthModalMode}
            onClose={() => setShowAuthModal(false)}
            onGoogleLogin={handleGoogleLogin}
            onEmailLogin={handleEmailLogin}
            onEmailSignup={handleEmailSignup}
            onPasswordReset={handlePasswordReset}
          />
        )}
      </>
    );
  }

  // 3. AUTHENTICATED SIMHA AI WORKSPACE (IMMEDIATELY ACCESSIBLE)
  return (
    <div className="workspace-shell fixed inset-0 flex overflow-hidden text-sm bg-[var(--bg)] text-[var(--text)]">
      <ConnectionStatus theme={theme} />

      <Sidebar
        theme={theme}
        chats={chats}
        setChats={setChats}
        activeChatId={activeChatId}
        setActiveChatId={setActiveChatId}
        setCurrentPage={setCurrentPage}
        currentPage={currentPage}
        createNewChat={createNewChat}
        profile={profile}
        handleLogout={handleLogout}
        isSidebarOpen={isSidebarOpen}
        setIsSidebarOpen={setIsSidebarOpen}
        isPro={isPro}
        daysRemaining={daysRemaining}
        selectedAgent={selectedAgent}
        setSelectedAgent={setSelectedAgent}
      />

      {/* Main viewport area */}
      <div className="flex-1 flex flex-col min-w-0 h-full overflow-hidden transition-all duration-300 lg:ml-[64px]">
        <Header
          setIsSidebarOpen={setIsSidebarOpen}
          isSidebarOpen={isSidebarOpen}
          activeChat={activeChat}
          currentPage={currentPage}
          createNewChat={createNewChat}
          usage={usage}
          isPro={isPro}
          daysRemaining={daysRemaining}
          selectedAgent={selectedAgent}
          setSelectedAgent={setSelectedAgent}
        />

        {/* Non-blocking AI Cluster status banner (only if warming up or degraded) */}
        {aiStatus === "warming_up" && (
          <div className="px-4 py-1.5 bg-primary/10 border-b border-primary/20 text-primary text-xs flex items-center justify-between shrink-0 z-10 animate-fade-in">
            <div className="flex items-center gap-2">
              <span className="w-2 h-2 rounded-full bg-primary animate-pulse" />
              <span>{backendMessage || "Simha AI cluster is warming up (cold-start). Workspaces are ready."}</span>
            </div>
            <button
              onClick={() => initBackendAndChats(user?.email)}
              className="text-[11px] font-semibold underline hover:text-primary transition"
            >
              Check Status
            </button>
          </div>
        )}

        {aiStatus === "degraded" && (
          <div className="px-4 py-1.5 bg-warning/10 border-b border-warning/20 text-warning text-xs flex items-center justify-between shrink-0 z-10 animate-fade-in">
            <div className="flex items-center gap-2">
              <AlertCircle size={14} className="text-warning shrink-0" />
              <span>{backendMessage || "AI inference is temporarily unreachable. You can continue browsing workspaces."}</span>
            </div>
            <button
              onClick={() => initBackendAndChats(user?.email)}
              className="text-[11px] font-semibold underline hover:text-warning transition"
            >
              Retry Connection
            </button>
          </div>
        )}

        {/* Dynamic Page Views */}
        {currentPage === "chat" && <button className="btn-ghost self-end mr-4" onClick={() => setCurrentPage("agent")}>Agent Mode</button>}
        {currentPage === "agent" && (
          <AgentMode
            navigate={setCurrentPage}
            onReauth={() => {
              signOut(auth).catch((error) => console.warn("[Auth] Sign-out failed:", error?.code));
              setAuthModalMode("login");
              setShowAuthModal(true);
            }}
          />
        )}
        {currentPage === "chat" && (
          <ChatArea
            theme={theme}
            chats={chats}
            setChats={setChats}
            activeChat={activeChat}
            activeChatId={activeChatId}
            onSavedChat={adoptSavedChat}
            onStartNewChat={createNewChat}
            onSendStart={() => { workspaceTouched.current = true; }}
            user={user}
            usage={usage}
            fetchUsage={() => fetchUsage(user?.email)}
            isPro={isPro}
            onNavigateToPricing={() => setCurrentPage("pricing")}
            selectedAgent={selectedAgent}
            setSelectedAgent={setSelectedAgent}
          />
        )}

        {currentPage === "pricing" && (
          <PricingPage
            onLegal={tab => { setLegalTab(tab); setCurrentPage("legal"); }}
            user={user}
            usage={usage}
            onBack={() => setCurrentPage("chat")}
            onUpgrade={() => fetchUsage(user?.email)}
          />
        )}

        {currentPage === "payment_status" && (
          <PaymentStatusPage
            onReturnToWorkspace={() => {
              fetchUsage(user?.email);
              setCurrentPage("chat");
            }}
            onRetryPayment={() => setCurrentPage("pricing")}
          />
        )}

        {currentPage === "admin" && (
          <AdminDashboard user={user} onBack={() => setCurrentPage("chat")} />
        )}

        {currentPage === "legal" && (
          <LegalPages key={legalTab} initialTab={legalTab} onBack={() => setCurrentPage("chat")} />
        )}

        {currentPage === "documents" && (
          <DocumentsPage
            theme={theme}
            user={user}
            setActiveChatId={setActiveChatId}
            setCurrentPage={setCurrentPage}
          />
        )}

        {currentPage === "history" && (
          <ChatHistoryPage
            theme={theme}
            chats={chats}
            setActiveChatId={setActiveChatId}
            setCurrentPage={setCurrentPage}
          />
        )}

        {currentPage === "email" && (
          <EmailComposer
            theme={theme}
            profile={profile}
            onClose={() => setCurrentPage("chat")}
            credits={usage?.messages_limit - usage?.messages_used}
            isPro={isPro}
            fetchCredits={() => fetchUsage(user?.email)}
          />
        )}

        {currentPage === "calendar" && (
          <CalendarComposer
            theme={theme}
            profile={profile}
            onClose={() => setCurrentPage("chat")}
            credits={usage?.messages_limit - usage?.messages_used}
            isPro={isPro}
            fetchCredits={() => fetchUsage(user?.email)}
          />
        )}

        {currentPage === "url" && (
          <UrlSummarizer
            theme={theme}
            onClose={() => setCurrentPage("chat")}
            credits={usage?.messages_limit - usage?.messages_used}
            isPro={isPro}
            fetchCredits={() => fetchUsage(user?.email)}
            userEmail={user?.email}
          />
        )}

        {currentPage === "settings" && (
          <SettingsPage
            theme={theme}
            profile={profile}
            setProfile={setProfile}
            isPro={isPro}
            daysRemaining={daysRemaining}
            onNavigateToPricing={() => setCurrentPage("pricing")}
          />
        )}
      </div>
    </div>
  );
}
