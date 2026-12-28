import QRCode from "qrcode";

export async function renderQrSvg(uri: string): Promise<string> {
  return QRCode.toString(uri, {
    type: "svg",
    errorCorrectionLevel: "M",
    margin: 2,
    color: {
      dark: "#0B0D0D",
      light: "#FFFFFF",
    },
  });
}
