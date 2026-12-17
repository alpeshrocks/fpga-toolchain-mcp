`timescale 1ns / 1ps
module hidden_tb;
    reg        clk = 1'b0;
    reg        rst = 1'b1;
    reg        en  = 1'b0;
    wire [7:0] count;
    wire       wrap;
    integer    errors = 0;
    integer    i;

    event_counter dut (.clk(clk), .rst(rst), .en(en), .count(count), .wrap(wrap));

    always #5 clk = ~clk;

    task check(input [7:0] expected, input [255:0] what);
        begin
            if (count !== expected) begin
                $display("FAIL: %0s: count=%0d expected=%0d at t=%0t", what, count, expected, $time);
                errors = errors + 1;
            end
        end
    endtask

    initial begin
        repeat (2) @(posedge clk);
        #1 check(8'd0, "reset");
        rst = 1'b0;
        en  = 1'b1;
        repeat (5) @(posedge clk);
        #1 check(8'd5, "counts when enabled");
        en = 1'b0;
        repeat (4) @(posedge clk);
        #1 check(8'd5, "holds when disabled");
        en = 1'b1;
        for (i = 0; i < 250; i = i + 1) @(posedge clk);
        #1 check(8'd255, "reaches maximum");
        if (wrap !== 1'b1) begin
            $display("FAIL: wrap not asserted at maximum at t=%0t", $time);
            errors = errors + 1;
        end
        en = 1'b0;
        #1;
        if (wrap !== 1'b0) begin
            $display("FAIL: wrap asserted while disabled at t=%0t", $time);
            errors = errors + 1;
        end
        en = 1'b1;
        @(posedge clk);
        #1 check(8'd0, "wraps to zero");
        if (errors == 0) $display("PASS: event_counter");
        $finish;
    end
endmodule
