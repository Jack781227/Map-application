import { describe, expect, test } from "bun:test";

import {
  createRootRoute,
  createRoute,
  createRouter,
} from "@tanstack/react-router";

import { landingPath } from "./landing";
import type { LandingFallback } from "./landing";

const routerWith = (
  ...pages: { path: string; landing?: boolean | number }[]
) => {
  const rootRoute = createRootRoute();

  return createRouter({
    routeTree: rootRoute.addChildren(
      pages.map(({ path, landing }) =>
        createRoute({
          getParentRoute: () => rootRoute,
          path,
          staticData: { landing },
        })
      )
    ),
  });
};

/** A `/cases` layout and its index route, at `/cases/`, each with its own `landing`. */
const casesIndexRouter = (
  layoutLanding: boolean | number | undefined,
  indexLanding: boolean | number | undefined
) => {
  const rootRoute = createRootRoute();

  const cases = createRoute({
    getParentRoute: () => rootRoute,
    path: "/cases",
    staticData: { landing: layoutLanding },
  });

  const casesIndex = createRoute({
    getParentRoute: () => cases,
    path: "/",
    staticData: { landing: indexLanding },
  });

  const other = createRoute({ getParentRoute: () => rootRoute, path: "/b" });

  return createRouter({
    routeTree: rootRoute.addChildren([cases.addChildren([casesIndex]), other]),
  });
};

/** A pathless `_app` layout, which has no URL of its own, around `/a`, and a page at `/b`. */
const pathlessRouter = (layoutLanding: boolean | number | undefined) => {
  const rootRoute = createRootRoute();

  const app = createRoute({
    getParentRoute: () => rootRoute,
    id: "_app",
    staticData: { landing: layoutLanding },
  });

  const a = createRoute({ getParentRoute: () => app, path: "/a" });
  const b = createRoute({ getParentRoute: () => rootRoute, path: "/b" });

  return createRouter({
    routeTree: rootRoute.addChildren([app.addChildren([a]), b]),
  });
};

const lastRoute: LandingFallback = (routes) => routes.at(-1);

/** Answers the route at `path`, whether or not it may be landed on. */
const routeAt =
  (path: string): LandingFallback =>
  (routes) =>
    routes.find((candidate) => candidate.fullPath === path);

describe("landingPath", () => {
  test("is the route that declares staticData.landing", () => {
    expect(
      landingPath(routerWith({ path: "/a" }, { path: "/b", landing: true }))
    ).toBe("/b");
  });

  test("is the strongest claim when several routes declare it", () => {
    const router = routerWith(
      { path: "/a", landing: true },
      { path: "/b", landing: 10 }
    );

    expect(landingPath(router)).toBe("/b");
  });

  test("goes to the route whose id sorts first between equal claims", () => {
    const router = routerWith(
      { path: "/b", landing: true },
      { path: "/a", landing: true }
    );

    expect(landingPath(router)).toBe("/a");
  });

  test("ignores a NaN claim, which could otherwise never be outranked", () => {
    const router = routerWith(
      { path: "/a", landing: Number.NaN },
      { path: "/b", landing: true }
    );

    expect(landingPath(router)).toBe("/b");
  });

  test("ignores a route that declares it false", () => {
    expect(
      landingPath(routerWith({ path: "/a", landing: false }))
    ).toBeUndefined();
  });

  test("is an index route's URL, not its `/cases/` fullPath the router would redirect away", () => {
    expect(landingPath(casesIndexRouter(undefined, true))).toBe("/cases");
  });

  test.each([
    ["a path param", "/a/$id"],
    ["an optional param", "/a/{-$lang}"],
    ["a splat", "/a/$"],
  ])(
    "skips a claim on a route with %s, which has no URL of its own",
    (_, path) => {
      const router = routerWith(
        { path, landing: 10 },
        { path: "/b", landing: true }
      );

      expect(landingPath(router)).toBe("/b");
    }
  );

  test("skips a claim on a pathless layout, so the fallbacks answer", () => {
    expect(landingPath(pathlessRouter(true), [lastRoute])).toBe("/b");
  });

  test("skips a claim on the root route, which wraps every page", () => {
    const rootRoute = createRootRoute({ staticData: { landing: true } });

    const router = createRouter({
      routeTree: rootRoute.addChildren([
        createRoute({ getParentRoute: () => rootRoute, path: "/b" }),
      ]),
    });

    expect(landingPath(router, [lastRoute])).toBe("/b");
  });

  test("skips a claim on a layout whose index route declares it false", () => {
    expect(landingPath(casesIndexRouter(10, false), [lastRoute])).toBe("/b");
  });

  test("is undefined when no route declares it, so `/` renders its own page", () => {
    expect(landingPath(routerWith({ path: "/a" }))).toBeUndefined();
  });
});

describe("landingPath's fallbacks", () => {
  test("answer when no route claims it", () => {
    expect(
      landingPath(routerWith({ path: "/a" }, { path: "/b" }), [lastRoute])
    ).toBe("/b");
  });

  test("are not asked when a route claims it", () => {
    const router = routerWith({ path: "/a", landing: true }, { path: "/b" });

    expect(landingPath(router, [lastRoute])).toBe("/a");
  });

  test("are told a route that declares it false may not be picked", () => {
    const router = routerWith({ path: "/a" }, { path: "/b", landing: false });
    const told: boolean[] = [];

    landingPath(router, [
      (routes, canLand) => {
        told.push(
          ...routes.filter((route) => route.fullPath !== "/").map(canLand)
        );

        return routes.find((route) => route.fullPath === "/a");
      },
    ]);

    expect(told).toEqual([true, false]);
  });

  test("cannot pick a route that declares it false, even ignoring canLand", () => {
    const router = routerWith({ path: "/a" }, { path: "/b", landing: false });

    expect(landingPath(router, [routeAt("/b")])).toBeUndefined();
    expect(landingPath(router, [routeAt("/b"), routeAt("/a")])).toBe("/a");
  });

  test("cannot pick a route with no URL of its own, even ignoring canLand", () => {
    const router = routerWith({ path: "/a/$id" }, { path: "/b" });

    expect(landingPath(router, [routeAt("/a/$id")])).toBeUndefined();
    expect(landingPath(router, [routeAt("/a/$id"), routeAt("/b")])).toBe("/b");
    expect(
      landingPath(pathlessRouter(undefined), [
        (routes) => routes.find((candidate) => candidate.id === "/_app"),
      ])
    ).toBeUndefined();
  });

  test("answer in order, an undefined answer passing to the next", () => {
    const router = routerWith({ path: "/a" });

    expect(
      landingPath(router, [routeAt("/missing"), routeAt("/a"), lastRoute])
    ).toBe("/a");
  });
});
