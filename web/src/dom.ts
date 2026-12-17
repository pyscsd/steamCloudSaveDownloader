export function element<T extends HTMLElement = HTMLElement>(selector: string, root: ParentNode = document): T {
  const match = root.querySelector<T>(selector);
  if (!match) throw new Error(`Missing element: ${selector}`);
  return match;
}
