import { FileUp } from "lucide-react";
import { NavLink } from "react-router-dom";

import type { DocumentKind } from "@/api/documents";
import { LinkButton } from "@/components/ui/controls";

export function UploadLink({ kind = "circular" }: { kind?: DocumentKind }) {
  return (
    <LinkButton variant="primary" to={`/documents/upload?kind=${kind}`}>
      <FileUp aria-hidden className="size-4 shrink-0" />
      {kind === "policy" ? "Upload policy" : "Upload circular"}
    </LinkButton>
  );
}

export function DocumentNav({ active }: { active: "circulars" | "policies" | "uploads" }) {
  return (
    <nav aria-label="Document collections" className="flex flex-wrap gap-x-5 border-b border-ink-soft">
      {[
        ["circulars", "/documents", "Circulars"],
        ["policies", "/documents/policies", "Internal policies"],
        ["uploads", "/documents/uploads", "Upload history"],
      ].map(([id, path, label]) => (
        <NavLink
          key={id}
          to={path}
          end
          aria-current={id === active ? "page" : undefined}
          className={`min-h-10 border-b-2 py-2 text-sm font-semibold no-underline transition-colors duration-200 ${
            id === active ? "border-ink text-ink" : "border-transparent text-ink-soft hover:border-rule"
          }`}
        >
          {label}
        </NavLink>
      ))}
    </nav>
  );
}
