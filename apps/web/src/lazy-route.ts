import type { AsyncRouteComponent } from "@tanstack/react-router";
import { createElement, use } from "react";
import type { ComponentType } from "react";

/** How an import of a route component settled: the component, or why it could not load. */
type Imported<TProps> =
  | { component: ComponentType<TProps> }
  | { error: unknown };

/**
 * Loads a code-split route component as `@tanstack/react-router`'s `lazyRouteComponent` does,
 * except when its chunk cannot load: the error always goes to the route's error component
 * (`RouteError`), which decides whether to reload. The router's own reload ignores
 * `navigator.onLine`, so offline it leaves the page for the browser's offline page, and it fails
 * before reaching the Reload button when the browser blocks storage. `vite.config.ts` makes every
 * route component TanStack Start splits load through this one. A route's own `errorComponent`
 * receives a missing chunk in place of the default `RouteError`, as a panel's error boundary does;
 * render `RouteError` from it to keep the reload and the Reload button.
 */
export const lazyRouteComponent = <TProps extends object, TKey extends string>(
  importer: () => Promise<Record<TKey, ComponentType<TProps>>>,
  exportName: TKey
): AsyncRouteComponent<TProps> => {
  // The latest import, shared by every render and preload until it fails.
  let importing: Promise<Imported<TProps>> | undefined;
  // A failed import is kept, so a render throws it again, until the next preload starts over.
  let failed = false;

  const importComponent = async (): Promise<Imported<TProps>> => {
    failed = false;

    try {
      const module = await importer();

      return { component: module[exportName] };
    } catch (error) {
      failed = true;

      return { error };
    }
  };

  const Lazy: AsyncRouteComponent<TProps> = (props) => {
    importing ??= importComponent();
    const imported = use(importing);

    if ("error" in imported) {
      throw imported.error;
    }

    return createElement(imported.component, props);
  };

  Lazy.preload = async () => {
    if (importing === undefined || failed) {
      importing = importComponent();
    }

    const imported = await importing;

    // Loaded in the browser, nothing is left to preload; the server reuses the import.
    if (!("error" in imported) && typeof window !== "undefined") {
      Lazy.preload = undefined;
    }
  };

  return Lazy;
};
