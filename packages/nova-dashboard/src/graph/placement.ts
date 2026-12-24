/**
 * Where an expanded cluster's members are drawn: inside the area of their own cluster.
 *
 * The settling step spreads the members hundreds of times wider than the clusters are
 * apart. Sigma scales the view to everything in it, so without a bound every other
 * cluster ends up on one dot.
 */

export interface Point {
  x: number;
  y: number;
}

/** Room for members: this part of the way to the nearest other cluster. */
const SHARE_OF_GAP = 0.4;
const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5));

/** How far from `centre` members may go without reaching another cluster's own area. */
export function memberRadius(centre: Point, others: Iterable<Point>): number {
  let nearest = Infinity;
  for (const o of others) {
    const d = Math.hypot(o.x - centre.x, o.y - centre.y);
    if (d > 0 && d < nearest) nearest = d;
  }
  return SHARE_OF_GAP * (Number.isFinite(nearest) ? nearest : 1);
}

/** `points` moved and scaled so that they fill the disc round `centre`, their shape kept. */
export function fitIntoDisc(points: readonly Point[], centre: Point, radius: number): Point[] {
  if (points.length === 0) return [];
  const mid = {
    x: points.reduce((sum, p) => sum + p.x, 0) / points.length,
    y: points.reduce((sum, p) => sum + p.y, 0) / points.length,
  };
  const widest = Math.max(...points.map((p) => Math.hypot(p.x - mid.x, p.y - mid.y)));
  if (points.length > 1 && !(widest > 0 && Number.isFinite(widest))) {
    // All on one point (a server older than the cluster layout), or no usable number:
    // an even spiral, the same one every time.
    return points.map((_, i) => {
      const r = radius * Math.sqrt((i + 0.5) / points.length);
      return { x: centre.x + r * Math.cos(i * GOLDEN_ANGLE), y: centre.y + r * Math.sin(i * GOLDEN_ANGLE) };
    });
  }
  const scale = widest > 0 ? radius / widest : 0;
  return points.map((p) => ({ x: centre.x + (p.x - mid.x) * scale, y: centre.y + (p.y - mid.y) * scale }));
}
