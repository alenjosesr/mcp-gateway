/**
 * Deleting an app, from its page or from the app list: one confirmation for
 * both. An app that has connected is in use somewhere, so the admin types its
 * name first.
 */
import { useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { del, enc } from "../api/client";
import type { AppSummary } from "../api/types";
import { ago } from "../lib/format";
import { ErrorBox } from "./ui/feedback";
import { ConfirmDialog, useToast } from "./ui/overlay";
import { Field, Input } from "./ui/primitives";

type Target = Pick<AppSummary, "name" | "last_used_at">;

export function DeleteAppDialog({
  app,
  open,
  onClose,
  onDeleted,
}: {
  app: Target | null;
  open: boolean;
  onClose: () => void;
  onDeleted: (name: string) => void;
}) {
  const name = app?.name ?? "";
  const queryClient = useQueryClient();
  const toast = useToast();
  const [typed, setTyped] = useState("");
  const remove = useMutation({
    mutationFn: () => del(`/api/apps/${enc(name)}`),
    onSuccess: () => {
      toast(`${name} is deleted, with its rules and keys.`);
      for (const key of ["tools", "overview"]) queryClient.invalidateQueries({ queryKey: [key] });
      onClose();
      onDeleted(name);
    },
  });
  const { reset } = remove;
  useEffect(() => {
    if (!open) {
      setTyped("");
      reset();
    }
  }, [open, reset]);
  const askName = !!app?.last_used_at;
  const ready = !askName || typed.trim() === name;
  return (
    <ConfirmDialog
      open={open && !!app}
      onClose={onClose}
      onConfirm={() => ready && remove.mutate()}
      busy={remove.isPending}
      confirmDisabled={!ready}
      title={`Delete ${name}?`}
      confirmLabel={`Delete ${name}`}
    >
      <p>Its rules and keys are deleted. Anything using its keys gets 401 within seconds.</p>
      {app?.last_used_at && <p className="mt-2 text-muted">It last called the gateway {ago(app.last_used_at)}.</p>}
      {askName && (
        <Field label={<>Type <code className="font-mono">{name}</code> to confirm</>} className="mt-4">
          {(p) => <Input {...p} mono autoFocus autoComplete="off" spellCheck={false} value={typed} onChange={(e) => setTyped(e.target.value)} />}
        </Field>
      )}
      <ErrorBox error={remove.error} what="Deleting the app" className="mt-3" />
    </ConfirmDialog>
  );
}
