export const SGI_BASE_PATH = "/sgi";

export function withSgiBasePath(path: string): string {
  if (!path.startsWith("/") || path.startsWith("//")) {
    return path;
  }

  const pathnameEnd = path.search(/[?#]/);
  const pathname = pathnameEnd === -1 ? path : path.slice(0, pathnameEnd);
  if (pathname === SGI_BASE_PATH || pathname.startsWith(`${SGI_BASE_PATH}/`)) {
    return path;
  }

  return `${SGI_BASE_PATH}${path}`;
}
