// Netlify 定时函数：每 5 分钟触发一次 signage-monitor 的检查。
// 部署要点：站点环境变量 GH_TOKEN = GitHub classic token（勾 repo + workflow）。
// 线上站点：https://app.netlify.com/projects/whimsical-marshmallow-c97c5f
export const config = { schedule: "*/5 * * * *" };

const REPO = "zhangguangzela/signage-monitor";
const WORKFLOW = "check.yml";

export default async () => {
  const token = process.env.GH_TOKEN;
  if (!token) {
    console.log("tick: GH_TOKEN missing");
    return new Response("missing token", { status: 200 });
  }
  try {
    const r = await fetch(
      `https://api.github.com/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches`,
      {
        method: "POST",
        headers: {
          authorization: `Bearer ${token}`,
          accept: "application/vnd.github+json",
          "content-type": "application/json",
          "x-github-api-version": "2022-11-28",
        },
        body: JSON.stringify({ ref: "main" }),
      },
    );
    console.log(`tick: dispatch -> ${r.status}`);
    return new Response(`dispatch ${r.status}`, { status: 200 });
  } catch (e) {
    console.log(`tick: error ${e}`);
    return new Response("error", { status: 200 });
  }
};
