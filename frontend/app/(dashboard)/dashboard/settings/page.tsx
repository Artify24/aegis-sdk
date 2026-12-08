"use client";

import { useState } from "react";
import { motion } from "motion/react";

import { useAuth } from "@/contexts/auth-context";
import { api } from "@/lib/api";
import { User, Building2, Key, ArrowRight, ShieldCheck, MailCheck, Loader2 } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { toast } from "sonner";

export default function SettingsPage() {
  const { user, activeWorkspace, refreshUser } = useAuth();
  const [mfaEnrollment, setMfaEnrollment] = useState<{
    secret: string;
    otpauth_uri: string;
    recovery_codes: string[];
  } | null>(null);
  const [verifyCode, setVerifyCode] = useState("");
  const [disablePassword, setDisablePassword] = useState("");
  const [disableCode, setDisableCode] = useState("");
  const [busy, setBusy] = useState(false);

  const container = {
    hidden: { opacity: 0 },
    show: {
      opacity: 1,
      transition: { staggerChildren: 0.1 },
    },
  };

  const item = {
    hidden: { opacity: 0, y: 10 },
    show: { opacity: 1, y: 0 },
  };

  const startMfaEnroll = async () => {
    setBusy(true);
    try {
      const res = await api.post("/auth/mfa/enroll");
      setMfaEnrollment(res.data);
    } catch {
      toast.error("Unable to start MFA enrollment.");
    } finally {
      setBusy(false);
    }
  };

  const confirmMfaEnroll = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      await api.post("/auth/mfa/verify", { code: verifyCode.trim() });
      toast.success("Two-factor authentication enabled.");
      setMfaEnrollment(null);
      setVerifyCode("");
      await refreshUser();
    } catch {
      toast.error("Invalid authenticator code.");
    } finally {
      setBusy(false);
    }
  };

  const handleDisableMfa = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      await api.post("/auth/mfa/disable", {
        password: disablePassword,
        code: disableCode.trim(),
      });
      toast.success("Two-factor authentication disabled.");
      setDisablePassword("");
      setDisableCode("");
      await refreshUser();
    } catch {
      toast.error("Failed to disable MFA. Check your password and code.");
    } finally {
      setBusy(false);
    }
  };

  const resendVerification = async () => {
    if (!user?.email) return;
    setBusy(true);
    try {
      await api.post("/auth/resend-verification", { email: user.email });
      toast.success("Verification link sent if your account is unverified.");
    } catch {
      toast.error("Unable to send verification link right now.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <motion.div
      initial="hidden"
      animate="show"
      variants={container}
      className="max-w-5xl mx-auto space-y-10 pb-16"
    >
      <motion.div variants={item} className="flex flex-col gap-2 relative">
        <div className="absolute -inset-x-6 -inset-y-4 z-0 bg-gradient-to-r from-sky-500/10 via-transparent to-transparent opacity-50 blur-2xl" />
        <h1 className="text-4xl font-display font-bold tracking-tight text-white relative z-10">Settings</h1>
        <p className="text-slate-400 text-lg relative z-10">
          Manage your workspace account preferences and security configuration.
        </p>
      </motion.div>

      <div className="grid grid-cols-1 md:grid-cols-12 gap-8">
        <motion.div variants={item} className="md:col-span-3 space-y-2">
          <div className="p-4 rounded-2xl bg-slate-900/40 border border-slate-800/80 space-y-2">
            <div className="flex items-center gap-2 text-xs font-semibold text-sky-400 uppercase tracking-wider">
              <User className="w-3.5 h-3.5" /> Account Identity
            </div>
            <p className="text-xs text-slate-400 leading-relaxed">
              Account metadata is synced from your authenticated Aegis Cloud session.
            </p>
          </div>
          <div className="p-4 rounded-2xl bg-slate-900/40 border border-slate-800/80 space-y-2">
            <div className="flex items-center gap-2 text-xs font-semibold text-emerald-400 uppercase tracking-wider">
              <Building2 className="w-3.5 h-3.5" /> Active Workspace
            </div>
            <p className="text-sm font-medium text-slate-200">{activeWorkspace?.name || "None selected"}</p>
            <p className="text-xs font-mono text-slate-500">
              {activeWorkspace?.slug ? `${activeWorkspace.slug} · ${activeWorkspace.plan}` : "Select a workspace from the header"}
            </p>
          </div>
          <Link href="/dashboard/projects" className="block">
            <Button
              variant="outline"
              className="w-full justify-between border-slate-800 bg-slate-900/40 text-slate-300 hover:text-white rounded-xl"
            >
              <span className="flex items-center gap-2">
                <Key className="w-4 h-4 text-sky-400" /> Manage API Keys
              </span>
              <ArrowRight className="w-4 h-4" />
            </Button>
          </Link>
        </motion.div>

        <motion.div variants={item} className="md:col-span-9 space-y-8">
          <div className="p-8 rounded-2xl bg-slate-900/40 border border-slate-800/80 backdrop-blur-md shadow-2xl relative overflow-hidden group">
            <div className="absolute top-0 right-0 p-32 bg-sky-500/5 rounded-full blur-3xl -translate-y-1/2 translate-x-1/2 group-hover:bg-sky-500/10 transition-colors duration-700" />

            <div className="flex items-center gap-6 border-b border-slate-800/80 pb-8 relative z-10">
              <div className="w-20 h-20 rounded-full bg-gradient-to-br from-slate-700 to-slate-800 flex items-center justify-center font-display font-bold text-2xl border-4 border-slate-900 shadow-xl text-slate-200">
                {user?.name?.substring(0, 2).toUpperCase() || "AG"}
              </div>
              <div className="flex-1">
                <h3 className="text-xl font-medium text-white tracking-tight">{user?.name || "Signed-in User"}</h3>
                <p className="text-slate-400 mt-1">{user?.email || "No active session"}</p>
              </div>
              <div className="flex items-center gap-2">
                {user?.is_verified ? (
                  <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                    <MailCheck className="w-3.5 h-3.5" /> Verified
                  </span>
                ) : (
                  <Button size="sm" variant="outline" disabled={busy} onClick={resendVerification}>
                    Verify Email
                  </Button>
                )}
              </div>
            </div>

            <div className="space-y-6 pt-8 relative z-10">
              <div className="grid gap-3">
                <Label htmlFor="name" className="text-slate-300 font-medium">
                  Display Name
                </Label>
                <Input
                  id="name"
                  value={user?.name || ""}
                  readOnly
                  className="bg-slate-950/50 border-slate-800 text-slate-300 h-12 rounded-xl"
                />
                <p className="text-sm text-slate-500">
                  Your identifier displayed on audit reports and approval receipts.
                </p>
              </div>
              <div className="grid gap-3">
                <Label htmlFor="email" className="text-slate-300 font-medium">
                  Email Address
                </Label>
                <Input
                  id="email"
                  value={user?.email || ""}
                  readOnly
                  type="email"
                  className="bg-slate-950/50 border-slate-800 text-slate-300 h-12 rounded-xl"
                />
              </div>
            </div>
          </div>

          <div className="p-8 rounded-2xl bg-slate-900/40 border border-slate-800/80 backdrop-blur-md shadow-2xl space-y-6">
            <div className="flex items-center justify-between">
              <div className="space-y-1">
                <h3 className="text-lg font-medium text-white flex items-center gap-2">
                  <ShieldCheck className="w-5 h-5 text-sky-400" /> Two-Factor Authentication (TOTP MFA)
                </h3>
                <p className="text-sm text-slate-400">
                  Protect approval decisions and workspace access with an authenticator app.
                </p>
              </div>
              <span
                className={`px-3 py-1 rounded-full text-xs font-medium border ${
                  user?.mfa_enabled
                    ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/30"
                    : "bg-slate-800 text-slate-400 border-slate-700"
                }`}
              >
                {user?.mfa_enabled ? "Enabled" : "Not Enabled"}
              </span>
            </div>

            {user?.mfa_enabled ? (
              <form onSubmit={handleDisableMfa} className="grid grid-cols-1 md:grid-cols-3 gap-3 pt-2">
                <Input
                  type="password"
                  required
                  placeholder="Current password"
                  value={disablePassword}
                  onChange={(e) => setDisablePassword(e.target.value)}
                  className="bg-slate-950/60 border-slate-800 text-white"
                />
                <Input
                  type="text"
                  required
                  placeholder="6-digit or recovery code"
                  value={disableCode}
                  onChange={(e) => setDisableCode(e.target.value)}
                  className="bg-slate-950/60 border-slate-800 text-white"
                />
                <Button type="submit" variant="destructive" disabled={busy}>
                  {busy ? <Loader2 className="w-4 h-4 animate-spin mr-2" /> : null}
                  Disable MFA
                </Button>
              </form>
            ) : mfaEnrollment ? (
              <div className="space-y-4 p-4 rounded-xl bg-slate-950/70 border border-slate-800">
                <div className="space-y-1">
                  <p className="text-xs uppercase tracking-wider text-slate-400">Setup Key (Base32)</p>
                  <p className="font-mono text-sm text-sky-300 select-all">{mfaEnrollment.secret}</p>
                </div>
                <div className="space-y-1">
                  <p className="text-xs uppercase tracking-wider text-slate-400">Recovery Codes (save safely)</p>
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 font-mono text-xs text-slate-200">
                    {mfaEnrollment.recovery_codes.map((code) => (
                      <span key={code} className="px-2 py-1 rounded bg-slate-900 border border-slate-800">
                        {code}
                      </span>
                    ))}
                  </div>
                </div>
                <form onSubmit={confirmMfaEnroll} className="flex gap-3">
                  <Input
                    type="text"
                    required
                    placeholder="Enter 6-digit code to confirm"
                    value={verifyCode}
                    onChange={(e) => setVerifyCode(e.target.value)}
                    className="bg-slate-900 border-slate-800 text-white max-w-xs"
                  />
                  <Button type="submit" disabled={busy}>
                    Activate MFA
                  </Button>
                </form>
              </div>
            ) : (
              <Button onClick={startMfaEnroll} disabled={busy}>
                {busy ? <Loader2 className="w-4 h-4 animate-spin mr-2" /> : null}
                Enable Two-Factor Authentication
              </Button>
            )}
          </div>
        </motion.div>
      </div>
    </motion.div>
  );
}
