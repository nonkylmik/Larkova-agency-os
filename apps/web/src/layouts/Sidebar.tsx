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

      <nav aria-label="Main" className="flex-1 overflow-y-auto px-3 py-5">
        {navGroups.map((group) => (
          <div key={group.label} className="mb-6 last:mb-0">
            <p className="mb-2 px-3 text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground/70">
              {group.label}
            </p>
            <ul className="flex flex-col gap-0.5">
              {group.items.map(({ path, label, icon: Icon }) => (
                <li key={path}>
                  <NavLink
                    to={path}
                    onClick={onNavigate}
                    className={({ isActive }) =>
                      cn(
                        "group relative flex items-center gap-3 rounded-lg border px-3 py-2.5 text-sm font-medium transition-colors",
                        isActive
                          ? "border-primary/40 bg-gradient-to-r from-primary/30 to-primary/10 text-foreground shadow-[0_6px_24px_-10px_rgb(116_87_255/0.6)]"
                          : "border-transparent text-muted-foreground hover:bg-secondary hover:text-foreground",
                      )
                    }
                  >
                    {({ isActive }) => (
                      <>
                        <Icon
                          aria-hidden="true"
                          className={cn(
                            "size-4",
                            isActive ? "text-foreground" : "text-muted-foreground group-hover:text-foreground",
                          )}
                        />
                        {label}
                      </>
                    )}
                  </NavLink>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </nav>

      <div className="border-t px-5 py-4">
        <p className="text-xs font-medium text-muted-foreground">Intelligent Growth. Engineered.</p>
        <p className="mt-1 text-[11px] text-muted-foreground/60">Milestone M1 · Identity &amp; access</p>
      </div>
    </div>
  );
}
