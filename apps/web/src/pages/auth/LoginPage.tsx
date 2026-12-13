import { useMutation } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router";

import { Button } from "@/components/ui/button";
import { Field, FormError, Input } from "@/components/ui/input";
import { useSession, useSetSession } from "@/hooks/use-session";
import { ApiError } from "@/services/api-client";
import { authService } from "@/services/auth";
import { AuthShell } from "@/pages/auth/AuthShell";

function loginErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.isNetworkError) return "The Larkova API could not be reached.";
    // 502: the proxy is up but the API behind it is not. 503: the API cannot sign anyone in.
    if (error.status === 502 || error.status === 503) return "Sign-in is temporarily unavailable. Try again shortly.";
  }
  return "Invalid email or password.";
}

export function LoginPage() {
  const session = useSession();
  const setSession = useSetSession();
  const navigate = useNavigate();
  const location = useLocation();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const destination = (location.state as { from?: string } | null)?.from ?? "/dashboard";

  const login = useMutation({
    mutationFn: () => authService.login(email, password),
    onSuccess: (result) => {
      setPassword("");
      setSession(result);
      navigate(destination, { replace: true });
    },
    onError: () => setPassword(""),
  });

  if (session.data) return <Navigate to={destination} replace />;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    login.mutate();
  };

  return (
    <AuthShell title="Sign in" subtitle="Access the Larkova Agency OS workspace.">
      <form onSubmit={submit} className="flex flex-col gap-4" noValidate>
        <Field label="Email" htmlFor="email">
          <Input
            id="email"
            type="email"
            autoComplete="username"
            required
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
        </Field>
        <Field label="Password" htmlFor="password">
          <Input
            id="password"
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
        </Field>
        <FormError message={login.isError ? loginErrorMessage(login.error) : null} />
        <Button type="submit" disabled={login.isPending || !email || !password}>
          {login.isPending ? "Signing in…" : "Sign in"}
        </Button>
      </form>
    </AuthShell>
  );
}
