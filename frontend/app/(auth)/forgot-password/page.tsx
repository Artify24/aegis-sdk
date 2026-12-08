"use client";

import { useState } from "react";
import Link from "next/link";
import { Shield, MailCheck, ArrowRight, Loader2 } from "lucide-react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { motion } from "motion/react";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!email.trim()) return;
    setIsLoading(true);
    setError(null);
    try {
      await api.post("/auth/forgot-password", { email: email.trim() });
      setSubmitted(true);
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(detail || "Unable to send password reset link.");
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.4 }}
      className="w-full max-w-md mx-auto"
    >
      <div className="flex justify-center mb-8">
        <Link href="/" className="flex items-center gap-2 group">
          <div className="w-10 h-10 bg-gradient-to-br from-sky-400 to-indigo-600 rounded-xl flex items-center justify-center shadow-[0_0_15px_rgba(56,189,248,0.4)] group-hover:shadow-[0_0_25px_rgba(56,189,248,0.6)] transition-all">
            <Shield className="w-5 h-5 text-white" />
          </div>
        </Link>
      </div>

      <Card className="border-slate-800 bg-slate-900/80 backdrop-blur-2xl shadow-2xl">
        <CardHeader className="space-y-2 text-center pb-6">
          <CardTitle className="text-2xl font-display">Reset Password</CardTitle>
          <CardDescription>
            {submitted
              ? "Check your inbox for reset instructions"
              : "Enter your account email to receive a password reset link"}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-5">
          {submitted ? (
            <div className="space-y-5 text-center">
              <div className="w-12 h-12 rounded-full bg-emerald-500/15 border border-emerald-500/30 flex items-center justify-center mx-auto">
                <MailCheck className="w-6 h-6 text-emerald-400" />
              </div>
              <p className="text-sm text-slate-300 leading-relaxed">
                If an account exists for <span className="font-medium text-white">{email}</span>, a reset link valid for 15 minutes has been sent.
              </p>
              <Link href="/login" className="block pt-2">
                <Button variant="outline" className="w-full">
                  Return to sign in
                </Button>
              </Link>
            </div>
          ) : (
            <form onSubmit={onSubmit} className="space-y-4">
              <div className="space-y-2">
                <Label htmlFor="reset-email" className="text-slate-300 text-xs uppercase tracking-wider font-semibold">
                  Email Address
                </Label>
                <Input
                  id="reset-email"
                  type="email"
                  required
                  placeholder="name@company.com"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  className="bg-slate-950/60 border-slate-800 text-white h-11"
                />
              </div>
              {error && (
                <p className="text-xs text-destructive">{error}</p>
              )}
              <Button type="submit" disabled={isLoading} className="w-full h-11">
                {isLoading ? <Loader2 className="w-4 h-4 animate-spin mr-2" /> : null}
                Send Reset Link
                <ArrowRight className="w-4 h-4 ml-2" />
              </Button>
              <Link href="/login" className="block text-center text-xs text-slate-400 hover:text-sky-400 pt-1">
                Back to sign in
              </Link>
            </form>
          )}
        </CardContent>
      </Card>
    </motion.div>
  );
}
