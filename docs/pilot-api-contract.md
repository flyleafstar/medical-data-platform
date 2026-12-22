# 单院 CSV 试点 API 契约

基础地址 `/api/pilot/v1`。JSON 成功响应 `{code:0,message:"OK",data:...}`；失败使用真实 HTTP 4xx/5xx，`{code:HTTP状态码,message:中文原因,data:null}`，不得转为模拟成功。

Cookie：`PILOT_SESSION`，HttpOnly、SameSite=Strict。登录/初始化/`auth/me` 的 data 为 `{user,csrfToken,mode:"LOCAL_H2",hospitalId}`；对已登录后的 POST 请求带 `X-CSRF-Token`。身份、医院由服务端会话决定，忽略外部租户头。setup/login 使用 JSON，不需要 CSRF token。`role` 单值 ADMIN/OPERATOR/REVIEWER/VIEWER。

## 账号

- GET `/setup/status` → `{setupRequired:boolean,mode:string}`。
- POST `/setup` `{username,password,displayName}` → session；仅首次创建 ADMIN。密码 12–72 字节，至少字母与数字；无默认账号密码。
- POST `/auth/login` `{username,password}` → session。
- GET `/auth/me` → session；未登录 401。
- POST `/auth/logout` → `{loggedOut:true}`。
- GET `/users` → `User[]`，仅 ADMIN。
- POST `/users` `{username,password,displayName,role}` → User，仅 ADMIN。
- POST `/users/{id}/disable` → User，仅 ADMIN；不得禁用自己。
- User：`{id,username,displayName,role,enabled,createdAt}`。日期时间使用 ISO UTC 字符串。

## 批次

- GET `/batches` → `Batch[]`，ADMIN/OPERATOR/REVIEWER；查询者仅使用已发布 records。
- POST `/batches` multipart `file` + `name` + `purpose` + `domain=VISIT|LAB` → Batch。仅 ADMIN/OPERATOR，CSV ≤5MB、10000数据行；同医院同文件摘要同 domain 重复上传返回原批次并带 `duplicate:true`，purpose 不同需报409而不是复用授权。
- GET `/batches/{id}` → Batch。
- POST `/batches/{id}/process` `{mapping:{targetField:sourceHeader},templateName?:string}` → Batch；仅 ADMIN/OPERATOR。映射未知字段拒绝，源文件额外列不进入标准记录。
- GET `/batches/{id}/records` → `Record[]`；处理人员/审核员可看，仅白名单标准字段，无原始敏感值。
- GET `/batches/{id}/issues` → `Issue[]`。
- POST `/batches/{id}/exclude` `{rows:number[],reason:string}` → Batch，仅 ADMIN/OPERATOR；rows 为CSV数据行号，首条数据为2。只可隔离有阻断问题的行。
- POST `/batches/{id}/review` `{decision:"APPROVE"|"REJECT",comment:string}` → Batch，仅 REVIEWER/ADMIN，禁止上传者及本版本最后处理/隔离操作者自审；通过后 status=PUBLISHED，拒绝为 REJECTED。
- POST `/batches/{id}/revoke` `{reason:string}` → Batch，仅 REVIEWER/ADMIN；已发布变 REVOKED，相关下载失效。
- Batch：`{id,name,purpose,domain,status,version,fileName,fileHash,fileSize,headers:string[],mapping:{[target]:source},totalRows,validRows,issueRows,excludedRows,createdBy,createdByName,createdAt,updatedAt,reviewedBy?,reviewComment?,duplicate?:boolean}`。
- 状态：RECEIVED → READY_REVIEW（处理完成，仍可能有阻断问题）→ PUBLISHED；另有 REJECTED/REVOKED/FAILED。处理同步执行；失败返回错误，不变成成功，保留可重试状态。仅 RECEIVED/READY_REVIEW/REJECTED/FAILED 允许重处理；每次重处理 version + 1，清空旧隔离/审核结论。
- Record：`{id,batchId,batchVersion,rowNumber,domain,patientKey,visitKey,department,visitDate,testName?,value?,unit?,testDate?,status:"VALID"|"BLOCKED"|"EXCLUDED"}`。patientKey/visitKey 是服务端 HMAC 派生的脱敏键。
- Issue：`{id,batchId,rowNumber,rule:"REQUIRED"|"TYPE"|"DATE"|"RANGE"|"DUPLICATE"|"PRIVACY",field,message,resolved:boolean,resolutionReason?:string}`；不返回原始敏感值。
- 映射目标 VISIT：`patientId,visitId,department,visitDate`；LAB：以上四项 + `testName,value,unit,testDate`。VISIT 前四项全必填；LAB 八项全必填。日期 YYYY-MM-DD，数值合法且有限；LAB 值域 -1000000..1000000 是数据异常保护边界，不是临床参考范围。

## 模板与正式查询

- GET `/templates` → `Template[]`，ADMIN/OPERATOR/REVIEWER。
- POST `/templates` `{name,domain,mapping}` → Template，仅 ADMIN/OPERATOR。
- Template：`{id,name,domain,mapping,createdAt}`；同名同domain更新，映射必须符合白名单。
- GET `/published-batches` → `[{id,name,domain,version,validRows,purpose}]`，所有登录用户，仅已发布批次，不含源文件信息。
- GET `/records?batchId=&patientKey=&department=&from=&to=&page=1&pageSize=20` → `{items:Record[],total,page,pageSize}`，所有登录用户；只返回 PUBLISHED 批次 VALID 记录，日期筛选为visitDate，pageSize最大100。范围绑定医院，不提供原始数据下载。

## 导出

- GET `/exports` → `Export[]`；ADMIN/REVIEWER可查看全院申请，其他人仅自己。
- POST `/exports` `{batchId,fields:string[],purpose,expiresInHours?:number,maxDownloads?:number}` → Export，所有登录用户。首版按一个已发布批次的全部有效记录导出，固定 batchVersion 与 recordIds；不接受客户端扩大到其它批次。expiresInHours默认24，范围1–72；maxDownloads默认1，范围1–5。
- 允许导出字段：`patientKey,visitKey,department,visitDate,testName,value,unit,testDate`；VISIT禁止LAB专属字段。至少选1项。
- POST `/exports/{id}/review` `{decision:"APPROVE"|"REJECT",comment}` → Export，仅 REVIEWER/ADMIN；两名不同账号批准，均不能是申请人。首次批准变 PENDING_SECOND，第二次变 APPROVED；拒绝为 REJECTED。
- POST `/exports/{id}/revoke` `{reason}` → Export，申请人或 REVIEWER/ADMIN。
- GET `/exports/{id}/download` → CSV附件，仅申请人可下载；需要Cookie及 `X-CSRF-Token`，校验来源；不带安全头不得消耗次数。仅APPROVED、未过期、未超次数且批次版本仍有效；计数原子增加，失败不返回文件。CSV公式注入防护。
- Export：`{id,batchId,batchName,batchVersion,fields:string[],purpose,status,requestedBy,requestedByName,createdAt,expiresAt,maxDownloads,downloadCount,recordCount,firstReviewer?,secondReviewer?,reviewComments:string[],fileHash?:string}`。
- 状态：PENDING_FIRST/PENDING_SECOND/APPROVED/REJECTED/REVOKED；过期请求在列表中呈现EXPIRED。

## 审计

- GET `/audit?limit=100` → `Audit[]`，ADMIN/REVIEWER；limit最大500。
- Audit：`{id,actor,action,target,detail,createdAt}`；不含密码、会话令牌或原始患者值。

开发默认 LOCAL_H2（本地持久化）；DM8部署需另行环境验收。未实现功能必须明确拒绝：原始DICOM、PDF、文本、医院在线连接、真实AI模型、身份复原。旧 `/api/v1` 仅 legacy-demo profile 存在且不属于试点API。
