import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { endpoints } from "@/api/endpoints";
import { PageHeader } from "@/components/lexicon";
import { Button } from "@/components/ui/controls";
import { Notice, RequestError, Skeleton } from "@/components/ui/feedback";
import { useWorkspace } from "@/hooks/queries";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { formatDateTime } from "@/lib/format";

const PROVIDER_REASON: Record<string, string> = {
  credential_missing: "No provider key configured",
  credential_file_invalid: "Provider configuration file is invalid",
  credential_invalid: "Provider configuration is invalid",
  scope_not_authorized: "Current workspace scope is ineligible",
  provider_access_denied: "Provider rejected the key or its permissions",
};

export default function WorkspaceSettings() {
  useDocumentTitle("Workspace settings");
  const workspace = useWorkspace();
  const client = useQueryClient();
  const change = useMutation({
    mutationFn: endpoints.workspaceMode,
    onSuccess: (result) => client.setQueryData(["workspace"], result),
  });
  const profile = workspace.data;

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Workspace settings"
        context="Review the active data scope and choose how RegDelta answers research questions."
      />
      {workspace.isPending && <Skeleton label="workspace settings" />}
      {workspace.isError && (
        <RequestError
          error={workspace.error}
          what="workspace settings"
          onRetry={() => void workspace.refetch()}
        />
      )}
      {profile && (
        <div className="max-w-3xl space-y-5 border border-rule bg-paper p-5 sm:p-7">
          <section aria-labelledby="data-scope" className="space-y-2">
            <h2 id="data-scope" className="border-b border-ink pb-2 font-serif text-xl font-bold">
              Data scope
            </h2>
            <p className="font-semibold">
              {profile.scope === "sample"
                ? "Fictional sample workspace"
                : profile.scope === "private"
                  ? "Private local workspace"
                  : profile.scope === "synthetic"
                    ? "Fictional upload workspace"
                    : "Local verification workspace"}
            </p>
            {profile.scope === "sample" && (
              <p className="text-sm text-ink-soft">
                Use the private demo workspace to import your own PDFs. Each workspace uses a separate local
                database.
              </p>
            )}
            {profile.scope === "private" && (
              <p className="text-sm text-ink-soft">
                Uploaded circulars and policies stay in this local workspace.
              </p>
            )}
          </section>
          <section aria-labelledby="research-mode" className="space-y-3">
            <h2 id="research-mode" className="border-b border-ink pb-2 font-serif text-xl font-bold">
              Research mode
            </h2>
            <p role="status" className="font-semibold">
              Current selection: {profile.mode === "auto" ? "AI Auto" : "Retrieval only"}
            </p>
            <div className="flex flex-wrap gap-2">
              <Button
                aria-pressed={profile.mode === "retrieval"}
                variant={profile.mode === "retrieval" ? "primary" : "secondary"}
                disabled={change.isPending}
                onClick={() => change.mutate("retrieval")}
              >
                Retrieval only
              </Button>
              <Button
                aria-pressed={profile.mode === "auto"}
                variant={profile.mode === "auto" ? "primary" : "secondary"}
                disabled={change.isPending || !profile.ai_available}
                onClick={() => change.mutate("auto")}
              >
                AI Auto
              </Button>
            </div>
            <p className="text-sm text-ink-soft">
              Retrieval only returns source passages. AI Auto requests a synthesized answer when the active
              workspace allows sharing and a hosted provider is configured.
            </p>
            {!profile.ai_available && (
              <Notice tone="unavailable" title="Hosted analysis unavailable">
                {profile.reason ?? "The server has no eligible hosted provider."}
              </Notice>
            )}
            {change.isError && <RequestError error={change.error} what="the new research mode" />}
            <Link to="/ask" className="text-sm font-semibold">
              Open Ask RegDelta
            </Link>
          </section>
          {Boolean(profile.providers?.length) && (
            <section aria-labelledby="hosted-providers" className="space-y-2">
              <h2 id="hosted-providers" className="border-b border-ink pb-2 font-serif text-xl font-bold">
                Hosted providers
              </h2>
              <ul className="divide-y divide-rule">
                {profile.providers?.map((provider) => (
                  <li key={provider.provider} className="space-y-1 py-2.5">
                    <p className="font-semibold">
                      {provider.provider === "groq"
                        ? "Groq"
                        : provider.provider === "cloudflare"
                          ? "Cloudflare Workers AI"
                          : provider.provider}
                    </p>
                    <p className="break-all text-sm text-ink-soft">{provider.model}</p>
                    <p className="text-sm">
                      {(
                        {
                          configured: "Configured · awaiting first response",
                          ready: "Ready",
                          limited: "Temporarily limited",
                          invalid_key: "Key rejected",
                        } as Record<string, string>
                      )[provider.status] ?? "Unavailable"}
                      {provider.reason
                        ? ` · ${PROVIDER_REASON[provider.reason] ?? provider.reason.replaceAll("_", " ")}`
                        : ""}
                      {provider.retry_at ? ` · Retry after ${formatDateTime(provider.retry_at)}` : ""}
                    </p>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      )}
    </div>
  );
}
