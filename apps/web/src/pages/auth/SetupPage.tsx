import { useMutation } from "@tanstack/react-query";
import { type FormEvent, useEffect, useState } from "react";
import { useNavigate } from "react-router";

import { Button } from "@/components/ui/button";
import { Field, FormError, Input } from "@/components/ui/input";
import { useSetSession } from "@/hooks/use-session";
import { discardSetupToken, takeSetupTokenFromLocation } from "@/lib/setup-token";
import { ApiError } from "@/services/api-client";
import { authService } from "@/services/auth";
import { AuthShell } from "@/pages/auth/AuthShell";

const MIN_LENGTH = 12;

/** Error text never includes the token or any server-provided detail beyond the message. */
function setupErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.code === "password_policy") return error.message;
  if (error instanceof ApiError && error.isNetworkError) return "The Larkova API could not be reached.";
  return "This setup link is invalid or has expired. Ask your administrator for a new one.";
}

export function SetupPage() {
  // Read the token from the fragment and strip it from the URL and history at once.
  const [token] = useState(takeSetupTokenFromLocation);
  const navigate = useNavigate();
  const setSession = useSetSession();
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");

  // Keep the router's own location in sync with the stripped URL.
  useEffect(() => {
    navigate("/setup", { replace: true });
  }, [navigate]);

  const setup = useMutation({
    mutationFn: () => authService.completeSetup(token ?? "", password, displayName.trim()),
    onSuccess: (session) => {
      discardSetupToken();
      setSession(session);
      navigate("/dashboard", { replace: true });
    },
    onError: (error) => {
      // A rejected link cannot be retried; a password-policy error can.
      if (!(error instanceof ApiError && error.code === "password_policy")) discardSetupToken();
    },
  });

  if (!token) {
    return (
      <AuthShell title="Setup link required" subtitle="Open the one-time link you received from your administrator.">
        <p className="text-sm text-muted-foreground">
          This page needs a valid setup link. Links expire after 24 hours and work only once.
        </p>
      </AuthShell>
    );
  }

  const mismatch = confirmation.length > 0 && password !== confirmation;
  const tooShort = password.length > 0 && password.length < MIN_LENGTH;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!mismatch && !tooShort) setup.mutate();
  };

  return (
    <AuthShell title="Set up your account" subtitle="Choose your password. Nobody else will ever know it.">
      <form onSubmit={submit} className="flex flex-col gap-4" noValidate>
        <Field label="Display name (optional)" htmlFor="display-name">
          <Input id="display-name" autoComplete="name" value={displayName}
                 onChange={(event) => setDisplayName(event.target.value)} />
        </Field>
        <Field label="New password" htmlFor="new-password" hint={`At least ${MIN_LENGTH} characters.`}>
          <Input id="new-password" type="password" autoComplete="new-password" value={password}
                 onChange={(event) => setPassword(event.target.value)} />
        </Field>
        <Field label="Confirm password" htmlFor="confirm-password">
          <Input id="confirm-password" type="password" autoComplete="new-password" value={confirmation}
                 onChange={(event) => setConfirmation(event.target.value)} />
        </Field>
        <FormError
          message={
            tooShort
              ? `Use at least ${MIN_LENGTH} characters.`
              : mismatch
                ? "The passwords do not match."
                : setup.isError
                  ? setupErrorMessage(setup.error)
                  : null
          }
        />
        <Button type="submit" disabled={setup.isPending || !password || mismatch || tooShort}>
          {setup.isPending ? "Setting up…" : "Activate account"}
        </Button>
      </form>
    </AuthShell>
  );
}
