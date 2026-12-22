import { Link } from "react-router-dom";
import { RecordBrowser } from "../components/RecordBrowser";
import { usePlatform } from "../context/PlatformContext";

export function SearchPage() {
  const { activeTenant, session } = usePlatform();
  const query = "?tenantId=" + encodeURIComponent(activeTenant.tenantId);
  return <>
    <div className="page-header">
      <div>
        <h1 className="page-title">数据检索</h1>
        <p className="page-desc">按事件或单条明细查询。日期已平移，独立资料的主索引不代表患者人数。</p>
      </div>
      <div className="page-actions">
        {session.user.role !== "VIEWER" && <Link className="btn" to={"/governance" + query}>标准映射</Link>}
        <Link className="btn" to={"/datasets" + query}>科研数据集</Link>
      </div>
    </div>
    <RecordBrowser/>
  </>;
}
