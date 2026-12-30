import { createContext, useContext } from "react";
import { stageParams, type DataScope } from "./StagePicker";

export const StageScope=createContext<DataScope|undefined>(undefined);
export const useStage=()=>useContext(StageScope);
export const stageBody=(s?:DataScope)=>s?{...stageParams(s),scopeDigest:s.digest}:{};
