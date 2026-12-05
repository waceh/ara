from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ara.parse.languages import cached_grammars

NEEDED = {"java", "python", "typescript"}
needs_grammars = pytest.mark.skipif(
    not NEEDED.issubset(set(cached_grammars())),
    reason="tree-sitter grammars not cached; run `ara setup grammars`")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                               "GIT_COMMITTER_EMAIL": "t@t", "HOME": str(cwd), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
                          ).stdout


def make_repo(root: Path, name: str, files: dict[str, str]) -> Path:
    repo = root / name
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    write_and_commit(repo, files, "initial")
    return repo


def write_and_commit(repo: Path, files: dict[str, str | None], message: str) -> None:
    for rel, content in files.items():
        p = repo / rel
        if content is None:
            p.unlink()
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


ORDER_API = {
    "src/main/java/com/acme/order/OrderCancelController.java": """package com.acme.order;

@RestController
@RequestMapping("/v1/orders")
public class OrderCancelController {
    private final OrderCancelService service;

    @PostMapping("/{orderId}/cancel")
    public CancelResult cancel(@PathVariable long orderId) {
        return service.cancelOrder(orderId);
    }
}
""",
    "src/main/java/com/acme/order/OrderCancelService.java": """package com.acme.order;

public class OrderCancelService {
    // 주문 취소 시 환불 요청을 보낸다
    public CancelResult cancelOrder(long orderId) {
        Order order = repository.find(orderId);
        if (order == null) {
            throw new OrderNotFoundException(orderId);
        }
        if (order.isShipped() || order.isLocked()) {
            throw new CancelNotAllowedException("shipped");
        }
        if (order.isPaid() && order.amount() > 0) {
            refundClient.requestRefund(order);
        } else if (order.hasCoupon()) {
            couponService.restore(order);
        }
        for (Item item : order.items()) {
            if (item.isGift() || item.isBundle()) {
                stock.restore(item);
            }
        }
        return validateAndFinish(order);
    }

    private CancelResult validateAndFinish(Order order) {
        return new CancelResult(order.id());
    }
}
""",
    "src/main/java/com/acme/order/OrderDto.java": """package com.acme.order;

public class OrderDto {
    private long orderId;
    public long getOrderId() { return orderId; }
    public void setOrderId(long id) { this.orderId = id; }
}
""",
    "src/main/resources/application.yml": "spring:\n  datasource:\n    password: s3cretValue99\n",
    ".env": "API_KEY=abcdef1234567890\n",
    "README.md": "# order-api\n\n주문 도메인 API. 주문 취소와 환불 요청을 담당한다.\n",
}

ORDER_WEB = {
    "src/api/order.ts": """export class OrderApi {
  cancel(orderId: number) {
    return this.http.post(`/v1/orders/${orderId}/cancel`);
  }
}

export const formatPrice = (n: number) => n.toLocaleString();
""",
    "src/pages/cancel.py": """from fastapi import APIRouter
router = APIRouter()

@router.get("/pages/cancel/{order_id}")
def cancel_page(order_id: int):
    return render("cancel.html", order_id=order_id)
""",
}


@pytest.fixture()
def ara_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("ARA_HOME", str(home))
    return home


@pytest.fixture()
def repos(tmp_path):
    root = tmp_path / "repos"
    return {
        "api": make_repo(root, "order-api", ORDER_API),
        "web": make_repo(root, "order-web", ORDER_WEB),
    }
