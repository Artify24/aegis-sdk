"use client";

import { useState } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import * as z from "zod";
import Link from "next/link";
import { Shield, Loader2, ArrowRight, KeyRound, Building2 } from "lucide-react";
import { useAuth } from "@/contexts/auth-context";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { motion } from "motion/react";

const loginSchema = z.object({
  email: z.string().email({ message: "Invalid email address" }),
  password: z.string().min(1, { message: "Password is required" }),
});

type LoginFormValues = z.infer<typeof loginSchema>;

export default function LoginPage() {
  const { login } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);

  // MFA challenge state
  const [mfaChallengeToken, setMfaChallengeToken] = useState<string | null>(null);
  const [mfaCode, setMfaCode] = useState("");

  // Enterprise SSO domain sign-in
  const [ssoMode, setSsoMode] = useState(false);
  const [ssoDomain, setSsoDomain] = useState("");

  const form = useForm<LoginFormValues>({
    resolver: zodResolver(loginSchema),
    defaultValues: {
      email: "",
      password: "",
    },
  });

  const completeLogin = (data: {
    user?: {
      user_id?: string;
      email?: string;
      username?: string;
      is_verified?: boolean;
      mfa_enabled?: boolean;
    };
  }, fallbackEmail: string) => {
    login({
      id: data.user?.user_id || "unknown",
      email: data.user?.email || fallbackEmail,
      name: data.user?.username || "User",
      is_verified: Boolean(data.user?.is_verified),
      mfa_enabled: Boolean(data.user?.mfa_enabled),
    });
  };

  const onSubmit = async (data: LoginFormValues) => {
    setIsLoading(true);
    setError(null);
    try {
      const response = await api.post("/auth/login", data, {
        headers: { "X-Auth-Transport": "cookie" },
      });
      if (response.data?.mfa_required && response.data?.challenge_token) {
        setMfaChallengeToken(response.data.challenge_token);
        return;
      }
      completeLogin(response.data, data.email);
    } catch (err: unknown) {
      const errObj = err as { response?: { data?: { message?: string; detail?: string } } };
      setError(
        errObj.response?.data?.message ||
          errObj.response?.data?.detail ||
          "An error occurred during login."
      );
    } finally {
      setIsLoading(false);
    }
  };

  const onSubmitMfa = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!mfaChallengeToken || !mfaCode.trim()) return;
    setIsLoading(true);
    setError(null);
    try {
      const response = await api.post(
        "/auth/mfa/challenge",
        { challenge_token: mfaChallengeToken, code: mfaCode.trim() },
        { headers: { "X-Auth-Transport": "cookie" } }
      );
      completeLogin(response.data, form.getValues("email"));
    } catch (err: unknown) {
      const errObj = err as { response?: { data?: { detail?: string } } };
      setError(errObj.response?.data?.detail || "Invalid verification code.");
    } finally {
      setIsLoading(false);
    }
  };

  const onSubmitSso = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!ssoDomain.trim()) return;
    setIsLoading(true);
    setError(null);
    try {
      const res = await api.get<{ authorization_url: string }>("/auth/sso/oidc/login", {
        params: { domain: ssoDomain.trim().toLowerCase() },
      });
      if (res.data?.authorization_url) {
        window.location.href = res.data.authorization_url;
      }
    } catch (err: unknown) {
      const errObj = err as { response?: { data?: { detail?: string } } };
      setError(errObj.response?.data?.detail || "Unable to start SSO sign-in for that domain.");
      setIsLoading(false);
    }
  };

  return (
    <motion.div
      initial={{ opacity: 0, y: 10, scale: 0.98 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      transition={{ duration: 0.5, ease: "easeOut" }}
      className="relative w-full max-w-md mx-auto"
    >
      <div className="absolute inset-0 bg-gradient-to-br from-sky-500/10 via-transparent to-indigo-500/10 blur-3xl -z-10 rounded-[3rem]" />

      <div className="flex justify-center mb-8">
        <Link href="/" className="flex flex-col items-center gap-3 group">
          <div className="w-12 h-12 bg-gradient-to-br from-sky-400 to-indigo-600 rounded-2xl flex items-center justify-center shadow-[0_0_20px_rgba(56,189,248,0.5)] group-hover:shadow-[0_0_35px_rgba(56,189,248,0.8)] group-hover:-translate-y-0.5 transition-all duration-300">
            <Shield className="w-6 h-6 text-white" />
          </div>
          <span className="text-lg font-display font-bold tracking-wide text-white group-hover:text-sky-400 transition-colors">
            Aegis Cloud
          </span>
        </Link>
      </div>

      <Card className="border-white/10 bg-slate-950/60 backdrop-blur-3xl shadow-[0_0_40px_rgba(0,0,0,0.5)] overflow-hidden">
        <div className="absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-sky-500/50 to-transparent" />

        <CardHeader className="space-y-3 text-center pb-8 pt-8">
          <CardTitle className="text-3xl font-display tracking-tight text-white">
            {mfaChallengeToken ? "Two-Factor Verification" : ssoMode ? "Enterprise SSO" : "Welcome back"}
          </CardTitle>
          <CardDescription className="text-slate-400 text-sm">
            {mfaChallengeToken
              ? "Enter the 6-digit code from your authenticator app or a recovery code"
              : ssoMode
              ? "Sign in with your organization's OIDC identity provider"
              : "Enter your credentials to access your workspace"}
          </CardDescription>
        </CardHeader>

        <CardContent className="px-8 pb-8">
          {mfaChallengeToken ? (
            <form onSubmit={onSubmitMfa} className="space-y-5">
              <div className="space-y-2">
                <Label htmlFor="mfa-code" className="text-slate-300 text-xs uppercase tracking-wider font-semibold">
                  Authenticator / Recovery Code
                </Label>
                <Input
                  id="mfa-code"
                  type="text"
                  autoFocus
                  required
                  placeholder="123456 or A1B2-C3D4-E5F6"
                  value={mfaCode}
                  onChange={(e) => setMfaCode(e.target.value)}
                  className="bg-slate-900/50 border-white/10 text-white h-11 font-mono tracking-widest"
                />
              </div>

              {error && (
                <div className="p-3 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-sm">
                  {error}
                </div>
              )}

              <Button type="submit" className="w-full h-11" disabled={isLoading}>
                {isLoading ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : <KeyRound className="w-4 h-4 mr-2" />}
                Verify & Sign In
              </Button>
              <Button
                type="button"
                variant="ghost"
                className="w-full text-slate-400"
                onClick={() => {
                  setMfaChallengeToken(null);
                  setMfaCode("");
                  setError(null);
                }}
              >
                Back to password login
              </Button>
            </form>
          ) : ssoMode ? (
            <form onSubmit={onSubmitSso} className="space-y-5">
              <div className="space-y-2">
                <Label htmlFor="sso-domain" className="text-slate-300 text-xs uppercase tracking-wider font-semibold">
                  Corporate Domain
                </Label>
                <Input
                  id="sso-domain"
                  type="text"
                  required
                  placeholder="acme.com"
                  value={ssoDomain}
                  onChange={(e) => setSsoDomain(e.target.value)}
                  className="bg-slate-900/50 border-white/10 text-white h-11"
                />
              </div>

              {error && (
                <div className="p-3 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-sm">
                  {error}
                </div>
              )}

              <Button type="submit" className="w-full h-11" disabled={isLoading}>
                {isLoading ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : <Building2 className="w-4 h-4 mr-2" />}
                Continue with SSO
              </Button>
              <Button
                type="button"
                variant="ghost"
                className="w-full text-slate-400"
                onClick={() => {
                  setSsoMode(false);
                  setError(null);
                }}
              >
                Use email & password instead
              </Button>
            </form>
          ) : (
            <form onSubmit={form.handleSubmit(onSubmit)} className="space-y-5">
              <div className="space-y-2">
                <Label htmlFor="email" className="text-slate-300 text-xs uppercase tracking-wider font-semibold">
                  Email Address
                </Label>
                <Input
                  id="email"
                  type="email"
                  placeholder="name@company.com"
                  {...form.register("email")}
                  className={`bg-slate-900/50 border-white/5 text-white placeholder:text-slate-600 h-11 transition-all ${
                    form.formState.errors.email
                      ? "border-destructive focus-visible:ring-destructive"
                      : "focus-visible:ring-sky-500 focus-visible:border-sky-500"
                  }`}
                />
                {form.formState.errors.email && (
                  <p className="text-xs text-destructive mt-1">{form.formState.errors.email.message}</p>
                )}
              </div>

              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <Label htmlFor="password" className="text-slate-300 text-xs uppercase tracking-wider font-semibold">
                    Password
                  </Label>
                  <Link href="/forgot-password" className="text-xs text-sky-400 hover:text-sky-300 transition-colors">
                    Forgot password?
                  </Link>
                </div>
                <Input
                  id="password"
                  type="password"
                  {...form.register("password")}
                  className={`bg-slate-900/50 border-white/5 text-white h-11 transition-all ${
                    form.formState.errors.password
                      ? "border-destructive focus-visible:ring-destructive"
                      : "focus-visible:ring-sky-500 focus-visible:border-sky-500"
                  }`}
                />
                {form.formState.errors.password && (
                  <p className="text-xs text-destructive mt-1">{form.formState.errors.password.message}</p>
                )}
              </div>

              {error && (
                <motion.div
                  initial={{ opacity: 0, height: 0 }}
                  animate={{ opacity: 1, height: "auto" }}
                  className="p-3 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-sm flex items-start gap-2"
                >
                  <div className="w-1.5 h-1.5 rounded-full bg-destructive mt-1.5 shrink-0" />
                  <span>{error}</span>
                </motion.div>
              )}

              <Button
                type="submit"
                className="w-full h-12 bg-gradient-to-r from-sky-500 to-indigo-600 hover:from-sky-400 hover:to-indigo-500 text-white font-semibold text-base shadow-[0_0_20px_rgba(56,189,248,0.3)] hover:shadow-[0_0_25px_rgba(56,189,248,0.5)] transition-all mt-6"
                disabled={isLoading}
              >
                {isLoading ? (
                  <Loader2 className="w-5 h-5 mr-2 animate-spin" />
                ) : (
                  <>
                    Sign In
                    <ArrowRight className="w-4 h-4 ml-2" />
                  </>
                )}
              </Button>

              <Button
                type="button"
                variant="outline"
                className="w-full h-10 border-slate-800 bg-slate-900/40 text-slate-300 hover:text-white"
                onClick={() => {
                  setSsoMode(true);
                  setError(null);
                }}
              >
                <Building2 className="w-4 h-4 mr-2 text-sky-400" />
                Sign in with Company SSO
              </Button>
            </form>
          )}
        </CardContent>
        <CardFooter className="flex justify-center border-t border-white/5 bg-slate-900/20 py-5 text-sm text-slate-400">
          Don&apos;t have an account?{" "}
          <Link href="/register" className="text-sky-400 hover:text-sky-300 font-medium ml-1.5 transition-colors">
            Sign up for free
          </Link>
        </CardFooter>
      </Card>
    </motion.div>
  );
}
