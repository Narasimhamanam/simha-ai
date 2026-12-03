import { useRef } from "react";
import { Check, ArrowLeft, ShieldCheck, Lock, Sparkles, Calendar } from "lucide-react";
import ProBilling from "../components/ProBilling";
import { formatInr, usePlans } from "../config/plans";

export default function PricingPage({ user, usage, onBack, onLegal, onUpgrade, onSignIn }) {
  const plans = usePlans();
  const billingRef = useRef(null);
  const monthly = plans.monthly;
  const yearly = plans.yearly;
  const isPassActive = usage?.is_premium || ["ASTRA_7_DAY", "SIMHA_7_DAY", "monthly", "yearly", "pro"].includes(usage?.plan);

  return (
    <div className="flex-1 flex flex-col h-full overflow-y-auto bg-[var(--bg)] text-[var(--text)] px-4 sm:px-6 py-8">
      <div className="max-w-4xl mx-auto w-full">
        {/* Back navigation */}
        <button
          onClick={onBack}
          className="inline-flex items-center gap-2 text-xs font-semibold text-[var(--muted)] hover:text-[var(--text)] mb-6 transition"
        >
          <ArrowLeft size={14} /> {user ? "Back to workspace" : "Back to home"}
        </button>

        {/* Active Pass Banner */}
        {isPassActive && (
          <div className="mb-6 max-w-2xl mx-auto p-4 rounded-2xl bg-success/10 border border-success/30 flex items-center justify-between gap-4">
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-xl bg-success/20 text-success flex items-center justify-center shrink-0">
                <Calendar size={20} />
              </div>
              <div className="text-left">
                <p className="text-xs font-bold text-success">Simha Pro Active</p>
                <p className="text-[11px] text-[var(--text)]">
                  Agent Mode, higher daily usage, and priority workspace features are unlocked.
                </p>
              </div>
            </div>
            <button onClick={onBack} className="btn-ghost !py-1.5 !px-3 text-xs shrink-0">
              Back to Chat
            </button>
          </div>
        )}

        {/* Razorpay Checkout & Billing */}
        <div ref={billingRef}>
          <ProBilling user={user} onLegal={onLegal} onPaymentSuccess={onUpgrade} />
          {!user && <button onClick={onSignIn} className="btn-simha mt-3">Sign in to view billing</button>}
        </div>

        {/* Plan Comparison */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-6 max-w-3xl mx-auto mt-8">
          <div className="glass-panel p-6 sm:p-8 flex flex-col justify-between border-[var(--border)]">
            <div>
              <div className="flex items-center justify-between mb-4">
                <h2 className="text-lg font-bold text-[var(--text)]">Simha Free</h2>
                <span className="text-xs px-2.5 py-0.5 rounded-full border border-[var(--border)] text-[var(--muted)]">
                  Default
                </span>
              </div>
              <div className="flex items-baseline gap-1 mb-6">
                <span className="text-3xl font-black">₹0</span>
                <span className="text-xs text-[var(--muted)]">/ forever</span>
              </div>
              <ul className="space-y-3 text-xs text-[var(--text)] mb-8">
                <li className="flex items-center gap-2.5">
                  <Check size={14} className="text-[var(--primary)] shrink-0" />
                  <span>10 messages per day</span>
                </li>
                <li className="flex items-center gap-2.5">
                  <Check size={14} className="text-[var(--primary)] shrink-0" />
                  <span>2 PDF uploads per day</span>
                </li>
                <li className="flex items-center gap-2.5">
                  <Check size={14} className="text-[var(--primary)] shrink-0" />
                  <span>Simha Chat, Code &amp; Study access</span>
                </li>
              </ul>
            </div>
            <button onClick={onBack} className="btn-ghost w-full !py-2.5 text-xs font-semibold">
              Continue with Free
            </button>
          </div>

          <div className="glass-panel p-6 sm:p-8 flex flex-col justify-between border-[var(--primary)]">
            <div>
              <div className="flex items-center justify-between mb-4">
                <h2 className="text-lg font-bold text-[var(--text)]">Simha Pro</h2>
                <span className="text-xs px-2.5 py-0.5 rounded-full bg-[var(--primary-glow)] text-[var(--primary)] font-bold">
                  Razorpay Checkout
                </span>
              </div>
              <p className="text-xs text-[var(--muted)] mb-6">
                Choose {monthly.name} ({formatInr(monthly.amount)} / {monthly.days} days) or {yearly.name} ({formatInr(yearly.amount)} / {yearly.days} days) in the billing panel above.
              </p>
              <ul className="space-y-3 text-xs text-[var(--text)] mb-8">
                <li className="flex items-center gap-2.5 font-semibold text-[var(--text)]">
                  <Check size={14} className="text-[var(--primary)] shrink-0" />
                  <span>Full Agent Mode workspace (résumé, company discovery, Gmail queue, Calendar)</span>
                </li>
                <li className="flex items-center gap-2.5">
                  <Check size={14} className="text-[var(--primary)] shrink-0" />
                  <span>100 messages/day &amp; 20 document uploads/day</span>
                </li>
                <li className="flex items-center gap-2.5">
                  <Check size={14} className="text-[var(--primary)] shrink-0" />
                  <span>Email &amp; Calendar AI drafting tools</span>
                </li>
              </ul>
            </div>
            <button onClick={() => user ? billingRef.current?.scrollIntoView({ behavior: "smooth" }) : onSignIn?.()} className="btn-simha w-full !py-2.5 text-xs font-bold">
              {user ? "Select Plan Above" : "Sign in to choose Pro"}
            </button>
          </div>
        </div>

        {/* Security Trust Badges */}
        <div className="mt-10 max-w-xl mx-auto flex flex-wrap items-center justify-center gap-6 text-[11px] text-[var(--muted)]">
          <div className="flex items-center gap-1.5">
            <ShieldCheck size={14} className="text-[var(--primary)]" />
            <span>Official Razorpay Payments</span>
          </div>
          <div className="flex items-center gap-1.5">
            <Lock size={14} className="text-[var(--primary)]" />
            <span>HMAC-SHA256 Verified Activation</span>
          </div>
          <div className="flex items-center gap-1.5">
            <Sparkles size={14} className="text-[var(--primary)]" />
            <span>Instant Server-Verified Entitlement</span>
          </div>
        </div>
      </div>
    </div>
  );
}
