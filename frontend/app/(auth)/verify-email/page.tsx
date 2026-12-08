"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Shield, CheckCircle2, AlertTriangle, Loader2 } from "lucide-react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

function VerifyEmailInner() {
  const searchParams = useSearchParams();
  const token = searchParams?.get("token") || "";
  const [status, setStatus] = useState<"verifying" | "verified" | "error">(
    token ? "verifying" : "error"
  );
  const [message, setMessage] = useState(
    token ? "Verifying your email address..." : "Missing verification token."
  );

  useEffect(() => {
    if (!token) return;
    let active = true;
    api
      .post("/auth/verify-email", { token })
      .then(() => {
        if (!active) return;
        setStatus("verified");
        setMessage("Your email address has been verified.");
      })
      .catch((err: unknown) => {
        if (!active) return;
        const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
        setStatus("error");
        setMessage(detail || "Verification link is invalid or expired.");
      });
    return () => {
      active = false;
    };
  }, [token]);

  return (
    <Card className="border-slate-800 bg-slate-900/80 backdrop-blur-2xl shadow-2xl w-full max-w-md mx-auto text-center">
      <CardHeader className="space-y-2 pb-4">
        <div className="w-10 h-10 bg-gradient-to-br from-sky-400 to-indigo-600 rounded-xl flex items-center justify-center mx-auto mb-2">
          <Shield className="w-5 h-5 text-white" />
        </div>
        <CardTitle className="text-2xl font-display">Email Verification</CardTitle>
        <CardDescription>Aegis Cloud Account Security</CardDescription>
      </CardHeader>
      <CardContent className="space-y-5">
        {status === "verifying" && <Loader2 className="w-10 h-10 text-sky-400 animate-spin mx-auto" />}
        {status === "verified" && <CheckCircle2 className="w-10 h-10 text-emerald-400 mx-auto" />}
        {status === "error" && <AlertTriangle className="w-10 h-10 text-amber-400 mx-auto" />}
        <p className="text-sm text-slate-300">{message}</p>
        <Link href="/login" className="block">
          <Button className="w-full">Continue to Sign In</Button>
        </Link>
      </CardContent>
    </Card>
  );
}

export default function VerifyEmailPage() {
  return (
    <Suspense fallback={<div className="text-center text-slate-400 p-8">Loading...</div>}>
      <VerifyEmailInner />
    </Suspense>
  );
}
