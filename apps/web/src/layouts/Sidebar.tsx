import { NavLink } from "react-router";

import { navGroups } from "@/app/navigation";
import { Wordmark } from "@/components/Wordmark";
import { cn } from "@/lib/utils";

export function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  return (
    <div className="flex h-full flex-col">
      <div className="flex h-16 shrink-0 items-center border-b px-5">
        <Wordmark />
      </div>

      <nav aria-label="Main" className="flex-1 overflow-y-auto px-3 py-4">
        {navGroups.map((group) => (
          <ul
            key={group.label}
            aria-label={group.label}
            className="flex flex-col gap-1 border-b py-3 first:pt-0 last:border-b-0"
          >
            {group.items.map(({ path, label, icon: Icon }) => (
              <li key={path}>
                <NavLink
                  to={path}
                  onClick={onNavigate}
                  className={({ isActive }) =>
                    cn(
                      "group relative flex items-center gap-3 rounded-md px-3 py-2.5 text-sm font-medium transition-colors",
                      isActive
                        ? "edge-rail bg-linear-to-r from-primary/12 to-primary/3 text-foreground shadow-glow-soft before:shadow-glow-soft"
                        : "text-muted-foreground hover:bg-secondary hover:text-foreground",
                    )
                  }
                >
                  {({ isActive }) => (
                    <>
                      <Icon
                        aria-hidden="true"
                        className={cn(
                          "size-4 shrink-0",
                          isActive ? "text-primary" : "text-muted-foreground group-hover:text-foreground",
                        )}
                      />
                      {label}
                    </>
                  )}
                </NavLink>
              </li>
            ))}
          </ul>
        ))}
      </nav>

      <div className="border-t px-5 py-4">
        <p className="text-xs font-medium text-muted-foreground">Intelligence behind every campaign.</p>
        <p className="mt-1 text-[11px] text-subtle">Milestone M1 · Identity &amp; access</p>
      </div>
    </div>
  );
}
