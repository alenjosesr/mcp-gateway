/**
 * Deleting a server, from its page or from the server list: one confirmation
 * for both. It names the apps that lose the server's tools, says that its
 * rules and approvals go too, and asks for the server's name when deleting it
 * would take something away (approved tools, or apps that use it). A draft (an
 * unfinished "Add a server") is simply discarded.
 */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { del, enc, get } from "../api/client";
import type { ServerDetail, ServerSummary } from "../api/types";
import { ErrorBox } from "./ui/feedback";
import { ConfirmDialog, useToast } from "./ui/overlay";
import { Field, Input } from "./ui/primitives";

type Target = Pick<ServerSummary, "name" | "state" | "source" | "tools_approved">;

/** Whether deleting asks for the name: when approved tools or apps would be lost. */
export function needsTypedName(s: Pick<ServerSummary, "state" | "tools_approved">, apps: number): boolean {
  return s.state !== "draft" && (s.tools_approved > 0 || apps > 0);
}

export function DeleteServerDialog({
  server,
  open,
  onClose,
  onDeleted,
}: {
  server: Target | null;
  open: boolean;
  onClose: () => void;
  /** After the delete: the page goes back to the list, or the list lets the row go. */
  onDeleted: (name: string) => void;
}) {
  const name = server?.name ?? "";
  const draft = server?.state === "draft";
  const queryClient = useQueryClient();
  const toast = useToast();
  const [typed, setTyped] = useState("");
  // The apps that use it come with the server's details (the same query as its page).
  const detail = useQuery({
    queryKey: ["server", name],
    queryFn: () => get<ServerDetail>(`/api/servers/${enc(name)}`),
    enabled: open && !!name && !draft,
  });
  const remove = useMutation({
    mutationFn: () => del(`/api/servers/${enc(name)}`),
    onSuccess: () => {
      toast(draft ? `The draft ${name} is discarded.` : `${name} is deleted, with its rules and approvals.`);
      for (const key of ["approvals", "overview", "tools", "apps"]) queryClient.invalidateQueries({ queryKey: [key] });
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

  const apps = detail.data?.apps ?? [];
  const known = draft || detail.isSuccess;
  const askName = !!server && known && needsTypedName(server, apps.length);
  const ready = known && (!askName || typed.trim() === name);

  return (
    <ConfirmDialog
      open={open && !!server}
      onClose={onClose}
      onConfirm={() => ready && remove.mutate()}
      busy={remove.isPending}
      confirmDisabled={!ready}
      title={draft ? `Discard the draft ${name}?` : `Delete ${name}?`}
      confirmLabel={draft ? "Discard draft" : `Delete ${name}`}
    >
      {draft ? (
        <p>Its setup isn't finished, so no app uses it. Its address and settings are deleted; a sign-in made for it stays under Sign-ins.</p>
      ) : (
        <>
          {detail.isPending ? (
            <p className="text-muted">Checking which apps use it…</p>
          ) : apps.length > 0 ? (
            <>
              <p>These apps lose its tools at once:</p>
              <ul className="mt-2 list-disc pl-5 font-mono text-[13px] text-ink">
                {apps.map((a) => (
                  <li key={a.name}>{a.name}</li>
                ))}
              </ul>
            </>
          ) : detail.isSuccess ? (
            <p>No app uses it.</p>
          ) : null}
          <ErrorBox error={detail.error} what="Checking which apps use it" className="mt-3" />
          <p className="mt-3 text-muted">
            Its rules and approvals are deleted too
            {server && server.tools_approved > 0 && <> ({server.tools_approved} approved tool{server.tools_approved === 1 ? "" : "s"})</>}. A new server with this name starts fresh, with every tool back in review.
          </p>
          {askName && (
            <Field label={<>Type <code className="font-mono">{name}</code> to confirm</>} className="mt-4">
              {(p) => <Input {...p} mono autoFocus autoComplete="off" spellCheck={false} value={typed} onChange={(e) => setTyped(e.target.value)} />}
            </Field>
          )}
        </>
      )}
      <ErrorBox error={remove.error} what={draft ? "Discarding the draft" : "Deleting the server"} className="mt-3" />
    </ConfirmDialog>
  );
}
