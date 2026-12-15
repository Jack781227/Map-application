import { resolvePath } from "@tanstack/react-router";
import type {
  AnyRouter,
  StaticDataRouteOption,
  TrailingSlashOption,
} from "@tanstack/react-router";

declare module "@tanstack/react-router" {
  interface StaticDataRouteOption {
    /**
     * Claim the app's landing page: `/` redirects to the strongest claim. `true` is a claim of rank
     * 0; a number is a claim of that rank, for a page that should win over the ordinary ones when
     * both are installed. Equal claims go to the route whose id sorts first. `false` keeps the
     * route from being the landing page at all, even through a fallback, and so does an index
     * route's `false` for its layout. A claim counts only on a route with a URL of its own: not a
     * pathless layout, nor a route with a `$` param, optional param or splat (see `landingPath`).
     */
    landing?: boolean | number;
  }
}

/**
 * What this file reads of a route in the router's `routesById`. Structural on purpose, so a capability
 * that does not import this file can type its own copy.
 */
export interface LandingRoute {
  id: string;
  fullPath: string;
  options: { staticData?: StaticDataRouteOption };
}

/**
 * Picks the route `/` goes to when no route claims it: given every route, in the router's order, and
 * whether a route may be picked (see `landingPath` for which may). It gets every route rather than
 * the eligible ones so it can order them as it would show them. `landingPath` refuses a route that
 * may not be picked, so `undefined` and a refused route both pass to the next fallback. Another
 * capability adds one as a module under `landing-fallbacks/`, such as a shell sending `/` to its
 * first nav entry.
 */
export type LandingFallback = (
  routes: readonly LandingRoute[],
  canLand: (route: LandingRoute) => boolean
) => LandingRoute | undefined;

/**
 * What `landingPath` reads of a route in the router's `routesById`, beyond `LandingRoute`: `path` is
 * undefined for a pathless layout. Named here because `AnyRoute` types them as `any`.
 */
interface RouterRoute extends LandingRoute {
  isRoot: boolean;
  path: string | undefined;
}

const refuses = (route: LandingRoute): boolean =>
  route.options.staticData?.landing === false;

/**
 * Whether a route has a URL of its own, one that opens it with no value to fill in: it has a path
 * (the root and a pathless layout have none, and resolve to their parent's URL), and its path has
 * no `$` param, optional `{-$param}` or `$` splat.
 */
const hasOwnUrl = (route: RouterRoute): boolean =>
  !route.isRoot && route.path !== undefined && !route.fullPath.includes("$");

/**
 * The routes `/` may go to, by id: those with a URL of their own that do not declare
 * `landing: false`, and whose URL does not open an index route that does — a layout's URL opens
 * its index route, `/cases` opening `/cases/`.
 */
const landableIds = (routes: readonly RouterRoute[]): ReadonlySet<string> => {
  const refusedPaths = new Set(
    routes.flatMap((route) => (refuses(route) ? [route.fullPath] : []))
  );

  return new Set(
    routes.flatMap((route) =>
      hasOwnUrl(route) &&
      !refuses(route) &&
      !refusedPaths.has(`${route.fullPath}/`)
        ? [route.id]
        : []
    )
  );
};

/**
 * The URL the router serves a route at: its `fullPath` with the trailing slash the router's
 * `trailingSlash` asks for. An index route's `fullPath` is `/cases/`, which the default `"never"`
 * redirects to `/cases`; going there directly saves `/` a second redirect.
 */
const urlOf = (
  // Typed here because `AnyRouter` leaves `trailingSlash` as `any`.
  router: { options: { trailingSlash?: TrailingSlashOption } },
  route: LandingRoute
): string => resolvePath("/", route.fullPath, router.options.trailingSlash);

/**
 * The path `/` redirects to: the route with the strongest `staticData.landing` claim, else the first
 * fallback's answer, if any. Routes are the registry — a capability that wants to be the app's front
 * door says so on its own route, so an app opens on whichever installed feature claims it most
 * strongly.
 *
 * Only a route that can land is a candidate, whether it claims or a fallback picks it: one with a
 * URL of its own and no `landing: false`. A route with a `$` param, an optional param or a splat
 * has no URL until its values are known, and a pathless layout (or the root) has none at all, so a
 * claim on one is skipped and a fallback's pick of one is refused: the next candidate answers. A
 * layout whose index route declares `landing: false` cannot land either, since its URL opens that
 * index route.
 */
export const landingPath = (
  router: AnyRouter,
  fallbacks: readonly LandingFallback[] = []
): string | undefined => {
  const routes = Object.values<RouterRoute>(router.routesById);
  const landable = landableIds(routes);
  const canLand = (route: LandingRoute): boolean => landable.has(route.id);
  let best: { rank: number; route: LandingRoute } | undefined;

  for (const route of routes) {
    const claim = route.options.staticData?.landing;

    if (claim === undefined || claim === false || !canLand(route)) {
      continue;
    }

    const rank = claim === true ? 0 : claim;

    // `NaN` compares false both ways, so a claim ranked with it could never be displaced.
    if (Number.isNaN(rank)) {
      continue;
    }

    if (
      !best ||
      rank > best.rank ||
      (rank === best.rank && route.id < best.route.id)
    ) {
      best = { rank, route };
    }
  }

  if (best) {
    return urlOf(router, best.route);
  }

  for (const fallback of fallbacks) {
    const route = fallback(routes, canLand);

    if (route !== undefined && canLand(route)) {
      return urlOf(router, route);
    }
  }

  return undefined;
};
