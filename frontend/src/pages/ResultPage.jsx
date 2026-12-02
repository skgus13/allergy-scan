import React from "react";
import ResultCard from "../components/ResultCard";

export default function ResultPage({ result, previewUrl }) {
  if (!result) return null;

  return <ResultCard result={result} previewUrl={previewUrl} />;
}
