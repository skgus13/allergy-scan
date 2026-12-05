import React from "react";

export default function ImageUploader({
  barcode,
  loading,
  errorMsg,
  onFileChange,
  onBarcodeChange,
  onSubmit,
}) {
  return (
    <section className="card">
      <h2>성분표 사진 촬영 또는 업로드</h2>
      <form onSubmit={onSubmit} className="upload-form">
        <input
          type="file"
          accept="image/*"
          capture="environment"
          onChange={onFileChange}
        />
        <input
          type="text"
          placeholder="(선택) 바코드 번호 입력 (예: 8801043014809)"
          value={barcode}
          onChange={(e) => onBarcodeChange(e.target.value)}
          className="text-input"
        />
        <button type="submit" className="btn-primary" disabled={loading}>
          {loading ? "OCR 및 알레르기 분석 중..." : "성분표 분석 시작"}
        </button>
      </form>
      {errorMsg && <p className="error-text">{errorMsg}</p>}
    </section>
  );
}
