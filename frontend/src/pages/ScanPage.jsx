import React from "react";
import ImageUploader from "../components/ImageUploader";

export default function ScanPage({
  barcode,
  loading,
  errorMsg,
  onFileChange,
  onBarcodeChange,
  onAnalyze,
}) {
  return (
    <ImageUploader
      barcode={barcode}
      loading={loading}
      errorMsg={errorMsg}
      onFileChange={onFileChange}
      onBarcodeChange={onBarcodeChange}
      onSubmit={onAnalyze}
    />
  );
}
