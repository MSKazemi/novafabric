/** The one troika-three-text export the viewer calls directly (the package ships no types). */
declare module "troika-three-text" {
  export interface TextBuilderConfig {
    defaultFontURL?: string | null;
    unicodeFontsURL?: string | null;
    sdfGlyphSize?: number;
    sdfExponent?: number;
    sdfMargin?: number;
    textureWidth?: number;
    useWorker?: boolean;
  }
  export function configureTextBuilder(config: TextBuilderConfig): void;
}
