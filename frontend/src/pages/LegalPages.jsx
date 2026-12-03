import { useState } from "react";
import { ArrowLeft, Shield, FileText, RefreshCw, AlertTriangle } from "lucide-react";
import { formatInr, usePlans } from "../config/plans";

export default function LegalPages({ initialTab = "terms", onBack }) {
  const [tab, setTab] = useState(initialTab);
  const plans = usePlans();

  const tabs = [
    { id: "terms", label: "Terms of Service", icon: FileText },
    { id: "privacy", label: "Privacy Policy", icon: Shield },
    { id: "refund", label: "Refund & Cancellation", icon: RefreshCw },
    { id: "disclaimer", label: "AI Usage Disclaimer", icon: AlertTriangle },
  ];

  return (
    <div className="flex-1 flex flex-col h-full overflow-y-auto bg-[var(--bg)] text-[var(--text)] px-4 sm:px-8 py-8">
      <div className="max-w-4xl mx-auto w-full">
        
        <button
          onClick={onBack}
          className="inline-flex items-center gap-1.5 text-xs text-[var(--muted)] hover:text-[var(--text)] mb-6 transition"
        >
          <ArrowLeft size={13} /> Return to Simha AI
        </button>

        {/* Tab Pills */}
        <div className="flex flex-wrap items-center gap-2 mb-8 p-1.5 rounded-2xl bg-text/5 border border-[var(--border)]">
          {tabs.map(({ id, label, icon: Icon }) => {
            const active = tab === id;
            return (
              <button
                key={id}
                onClick={() => setTab(id)}
                className={`flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-bold transition-all ${
                  active
                    ? "bg-[var(--primary)] text-[var(--bg)] shadow-md shadow-[var(--primary-glow)]"
                    : "text-[var(--muted)] hover:text-[var(--text)]"
                }`}
              >
                <Icon size={14} />
                <span>{label}</span>
              </button>
            );
          })}
        </div>

        {/* Content */}
        <div className="glass-panel p-6 sm:p-10 space-y-6 text-xs text-[var(--text)] leading-relaxed animate-fade-in">
          
          {tab === "terms" && (
            <div>
              <h1 className="text-xl font-extrabold text-[var(--text)] mb-4">Terms of Service</h1>
              <p className="mb-3">
                Welcome to <strong>Simha AI</strong>. By accessing or using our platform, you agree to be bound by these Terms of Service.
              </p>
              <h2 className="text-sm font-bold text-[var(--text)] mt-4 mb-2">1. Permitted Use</h2>
              <p className="mb-3">
                Simha AI provides domain-assisted computing tools for study, software engineering, productivity, document analysis, and conversational interaction. You agree not to use the platform for unlawful, harmful, or abusive generation of malicious code, deceptive materials, or unauthorized scraping.
              </p>
              <h2 className="text-sm font-bold text-[var(--text)] mt-4 mb-2">2. Independent Application Notice</h2>
              <p className="mb-3">
                Simha AI is an independent multi-agent software platform. Simha AI is not affiliated with, sponsored by, or endorsed by OpenAI, Google, Anthropic, or any other foundation model research lab.
              </p>
              <h2 className="text-sm font-bold text-[var(--text)] mt-4 mb-2">3. Subscription & Plans</h2>
              <p className="mb-3">
                Simha Pro is offered as fixed-duration plans ({plans.monthly.name} at {formatInr(plans.monthly.amount)} for {plans.monthly.days} days, and {plans.yearly.name} at {formatInr(plans.yearly.amount)} for {plans.yearly.days} days). At the end of the plan duration, account privileges revert to the Free plan unless renewed by the user.
              </p>
            </div>
          )}

          {tab === "privacy" && (
            <div>
              <h1 className="text-xl font-extrabold text-[var(--text)] mb-4">Privacy Policy</h1>
              <p className="mb-3">
                Your privacy and data security are central to Simha AI's architecture. This policy details our data practices:
              </p>
              <h2 className="text-sm font-bold text-[var(--text)] mt-4 mb-2">1. Information We Collect</h2>
              <p className="mb-3">
                We store account email, display name, and avatar provided via Google OAuth. We store your chat history and uploaded document metadata strictly scoped to your private account.
              </p>
              <h2 className="text-sm font-bold text-[var(--text)] mt-4 mb-2">2. Payment Data Security</h2>
              <p className="mb-3">
                All financial payments are handled exclusively through Razorpay. Simha AI never stores, processes, or transmits sensitive payment information (such as credit/debit card numbers, CVV, or UPI PINs).
              </p>
              <h2 className="text-sm font-bold text-[var(--text)] mt-4 mb-2">3. Data Isolation</h2>
              <p className="mb-3">
                Multi-tenant data isolation is enforced at the database query level. No user can access or view another user's documents, chats, or transaction logs.
              </p>
              <h2 className="text-sm font-bold text-[var(--text)] mt-4 mb-2">4. Optional Google Workspace access</h2>
              <p className="mb-3">
                Workspace access is separate from signing in to Simha. When you connect Google Workspace, Simha uses your account identity to identify the connected mailbox. Gmail access is send-only: Simha sends the approved messages and attachments from that account and does not read your Gmail inbox. Calendar access is used to create events you confirm, including any guest details you enter.
              </p>
              <p className="mb-3">
                Connection credentials are stored encrypted while connected. Use Disconnect Google in Agent Mode or Settings to remove them and request revocation. This does not remove messages or events already delivered to Google or their recipients. Simha stores the information needed to show and manage your approved drafts, queue status and event results in your account.
              </p>
              <p className="mb-3">
                Simha uses Google Workspace data to provide these user-facing features, not for advertising, sale, or training general AI models. A résumé excerpt may go to our drafting provider when you ask Simha to draft a message; Simha does not send your Gmail or Calendar credentials or inbox contents to that provider. See the <a className="underline" href="https://developers.google.com/terms/api-services-user-data-policy">Google API Services User Data Policy</a> for Google’s Limited Use requirements.
              </p>
            </div>
          )}

          {tab === "refund" && (
            <div>
              <h1 className="text-xl font-extrabold text-[var(--text)] mb-4">Refund & Cancellation Policy</h1>
              <p className="mb-3">
                We strive for total customer satisfaction with Simha Pro ({plans.monthly.name} {formatInr(plans.monthly.amount)} / {plans.monthly.days} days; {plans.yearly.name} {formatInr(plans.yearly.amount)} / {plans.yearly.days} days).
              </p>
              <h2 className="text-sm font-bold text-[var(--text)] mt-4 mb-2">1. Non-Recurring Nature</h2>
              <p className="mb-3">
                Simha Pro passes are one-time fixed-duration purchases, not automatic recurring subscriptions. There are no automatic renewals unless you explicitly start a new checkout.
              </p>
              <h2 className="text-sm font-bold text-[var(--text)] mt-4 mb-2">2. Refund Eligibility</h2>
              <p className="mb-3">
                If your payment was debited via Razorpay but a gateway error prevented entitlement activation within 24 hours, you are entitled to an immediate resolution or a full refund upon verification by our support team.
              </p>
            </div>
          )}

          {tab === "disclaimer" && (
            <div>
              <h1 className="text-xl font-extrabold text-[var(--text)] mb-4">AI Model & Usage Disclaimer</h1>
              <div className="p-4 rounded-xl bg-warning/10 border border-warning/25 text-warning mb-4">
                <strong>Critical Notice:</strong> Simha AI is an independent software application and is not an official OpenAI product, nor does it purport to represent OpenAI.
              </div>
              <p className="mb-3">
                1. <strong>Third-Party Model Infrastructure:</strong> Simha AI routes computational queries through licensed, commercial inference providers (such as Groq, Meta Llama, and Qwen open-weights models). We do not claim proprietary ownership over third-party models.
              </p>
              <p className="mb-3">
                2. <strong>AI Generated Content:</strong> AI responses may occasionally contain inaccuracies. Simha AI outputs should be independently validated for critical financial, legal, medical, or life-safety applications.
              </p>
              <p className="mb-3">
                3. <strong>Fair Use & Quotas:</strong> We do not promise unlimited AI queries. All access is governed by cost-control quotas to ensure equitable quality of service for all users.
              </p>
            </div>
          )}

        </div>
      </div>
    </div>
  );
}
