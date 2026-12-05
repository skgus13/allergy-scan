import React from "react";
import ImageUploader from "../components/ImageUploader";

export default function ScanPage({
  loading,
  errorMsg,
  onFileChange,
  onAnalyze,
}) {
  return (
    <ImageUploader
      loading={loading}
      errorMsg={errorMsg}
      onFileChange={onFileChange}
      onSubmit={onAnalyze}
    />
  );
}
